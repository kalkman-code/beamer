"""The Windows Overview's whole-screen defects stay fixed: whole menu values when the row has room,
highlights that keep their control's own inner padding, one focus ring, a pressed state distinct from
hover, captions on one line when their row holds them, the audio warning at every width, a scroll cue
on overflow and aligned cards that fit their contents. Real offscreen widgets on synthetic settings."""
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPalette
from PySide6.QtWidgets import (QApplication, QScrollArea, QStyle, QStyleOptionButton, QStyleOptionComboBox)
from PySide6.QtTest import QTest

from core.audio_service import OUTPUT_LOST_STATUS
from core.i18n import tr
from qt_pointer import move_popup_pointer

import platform_parts
import test_map160
import test_qtport_pages as fixture
from test_overview_scrolled import SETTINGS_SIZES
import theme
import tokens
import widgets


def load_tests(loader, tests, pattern):
    # Restrict discovery to this module. The map fixture runs its own tests separately.
    return unittest.TestSuite(OverviewStates(name) for name in sorted(vars(OverviewStates)) if name.startswith('test_'))


def caption_room(combo):
    option = QStyleOptionComboBox()
    combo.initStyleOption(option)
    field = combo.style().subControlRect(
        QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, combo)
    return field.width() - 2


def one_line(label):
    metrics = label.fontMetrics()
    return label.heightForWidth(label.width()) <= metrics.lineSpacing() + metrics.leading() + 1 \
        if label.hasHeightForWidth() else label.height() < 2 * metrics.lineSpacing()


def near(first, second, tolerance=40):
    return all(abs(a - b) <= tolerance for a, b in zip(first.getRgb()[:3], second.getRgb()[:3]))


def combo_caption_image(combo, text, field):
    option = QStyleOptionComboBox()
    combo.initStyleOption(option)
    option.currentText = text
    image = QImage(combo.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(combo.palette().color(QPalette.ColorRole.Button))
    painter = QPainter(image)
    combo.style().drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option, painter, combo)
    combo.style().drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option, painter, combo)
    painter.end()
    return image.copy(field)


class OverviewStates(test_map160.PageMap):
    SIZES = ((1024, 768), (640, 720), (1100, 700))

    def show_overview(self, size, appearance='light'):
        page = self.overview()
        self.window._apply_appearance(appearance)
        self.window.resize(*size)
        fixture.settle(self.app)
        return page

    def scroll_area(self):
        current = self.window.stack.currentWidget()
        return current if isinstance(current, QScrollArea) else current.findChild(QScrollArea)

    def links(self, page):
        return [link for link in (page.connection_link, *page.links.values()) if link.isVisibleTo(self.window)]

    # (1, 2) Menus

    def test_menus_show_their_whole_value_when_the_row_has_room(self):
        for size in self.SIZES:
            page = self.show_overview(size)
            for key in ('input', 'output', 'appearance', 'profile'):
                control = page.controls[key]
                if not control.isVisibleTo(self.window):
                    continue
                text = control.currentText()
                # The same test the menu's paint applies before it draws an ellipsis.
                shown = control.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, caption_room(control))
                self.assertEqual(shown, text, (size, key, control.width()))
                self.assertLessEqual(control.geometry().right(), control.parentWidget().width(), (size, key))

    def test_a_full_menu_elides_and_shows_its_whole_value_as_the_tooltip(self):
        page = self.show_overview((1024, 768))
        value = 'Synthetic headset with a long model name that cannot fit in the output control'
        page._menu('output', [('test-headset', value)], 'test-headset', True)
        control = page.controls['output']
        self.scroll_to_control(control)
        fixture.settle(self.app)
        painted = control.grab().toImage()
        self.assertEqual(control.currentText(), value)
        room = caption_room(control)
        self.assertGreater(control.fontMetrics().horizontalAdvance(value), room)
        displayed = control.fontMetrics().elidedText(value, Qt.TextElideMode.ElideRight, room)
        self.assertTrue(displayed.endswith('…'))
        self.assertFalse(painted.isNull())
        option = QStyleOptionComboBox()
        control.initStyleOption(option)
        field = control.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, control)
        ellipsis_left = field.x() + 1 + control.fontMetrics().horizontalAdvance(displayed[:-1])
        ellipsis_right = ellipsis_left + control.fontMetrics().horizontalAdvance('…')
        painted_caption = painted.copy(field)
        self.assertEqual(painted_caption, combo_caption_image(control, displayed, field),
                         'the captured caption must match the reference elided render')
        self.assertNotEqual(painted_caption, combo_caption_image(control, value, field),
                            'the captured caption must differ from the clipped full string')
        text_colour = control.palette().color(QPalette.ColorRole.Text)
        self.assertTrue(any(
            near(painted.pixelColor(x, y), text_colour, tolerance=80)
            for x in range(ellipsis_left, min(ellipsis_right, field.right() - 1) + 1)
            for y in range(field.top(), field.bottom() + 1)
        ), 'the captured caption must paint the expected ellipsis')
        self.assertEqual(control.toolTip(), value)

    def test_input_popup_has_its_own_frame_and_padded_hover_row(self):
        widgets.keyboard_navigation()
        for appearance in ('light', 'dark'):
            with self.subTest(appearance=appearance):
                page = self.show_overview((1227, 900), appearance)
                # Wayland disables the input-mode menu (a disabled popup takes no pointer events);
                # the Appearance menu opens the same Overview popup.
                combo = page.controls['appearance' if platform_parts.WAYLAND else 'input']
                self.assertTrue(combo.isEnabled())
                combo.showPopup()
                QTest.qWait(80)
                view = combo.view()
                container = view.parentWidget()
                current = combo.currentIndex()
                row = (current + 1) % view.model().rowCount()
                rect = view.visualRect(view.model().index(row, 0))
                before = container.grab().toImage()
                move_popup_pointer(view, rect.center())
                QTest.qWait(80)
                image = container.grab().toImage()
                edge = QColor(theme.colour('edge'))
                panel = QColor(theme.colour('panel'))
                pointed = QColor(theme._mix(theme.colour('well'), theme.colour('ink'), 0.08))
                selected = QColor(theme.colour('signal_dim'))

                def close(first, second):
                    return max(abs(first.red() - second.red()), abs(first.green() - second.green()),
                               abs(first.blue() - second.blue())) <= 6

                self.assertTrue(close(image.pixelColor(0, image.height() // 2), edge))
                self.assertTrue(close(image.pixelColor(2, image.height() // 2), panel))
                top_left = view.viewport().mapTo(container, rect.topLeft())
                middle = top_left.y() + rect.height() // 2
                self.assertTrue(close(image.pixelColor(top_left.x() - 2, middle), panel))
                actual = image.pixelColor(top_left.x() + 2, middle)
                self.assertTrue(close(before.pixelColor(top_left.x() + 2, middle), panel))
                self.assertTrue(close(actual, pointed) or close(actual, selected),
                                (actual.name(), pointed.name(), selected.name(), row))
                move_popup_pointer(view, view.visualRect(view.model().index(current, 0)).center())
                QTest.qWait(80)
                cleared = container.grab().toImage().pixelColor(top_left.x() + 2, middle)
                self.assertTrue(close(cleared, panel), (cleared.name(), panel.name(), row))
                combo.hidePopup()

    def test_keyboard_crossing_and_both_popup_capture_states(self):
        window = self.window
        navigation = widgets.keyboard_navigation()
        self.addCleanup(navigation.set, False)
        audio = dict(available=True, permission='ready', outputs=[
            dict(id='headphones', name='Synthetic headphones', available=True)])
        with (
            patch.object(window, '_grants_in', return_value=True),
            patch.object(window, '_input_controller_blocked', False),
            patch.object(window.audio_service, 'snapshot', return_value=audio),
        ):
            window.audio_page.refresh()
            for appearance in ('light', 'dark'):
                for size in SETTINGS_SIZES:
                    with self.subTest(appearance=appearance, size=size):
                        page = self.show_overview(size, appearance)
                        page.refresh()
                        crossing = page.controls['crossing']
                        link = page.links['crossing']
                        self.scroll_to_control(link)
                        self.app.setActiveWindow(window)
                        link.setFocus(Qt.FocusReason.TabFocusReason)
                        QTest.keyClick(window.windowHandle(), Qt.Key.Key_Tab)
                        fixture.settle(self.app)
                        self.assertTrue(widgets.focus_ring_visible(crossing))
                        self.assertTrue(crossing.visibleRegion().contains(crossing.rect()))
                        suffix = f'{appearance}-{size[0]}x{size[1]}'
                        self.save_state(window, f'crossing-focus-{suffix}')
                        for key in ('input', 'output'):
                            control = page.controls[key]
                            self.scroll_to_control(control)
                            if key == 'input' and platform_parts.WAYLAND:
                                # Wayland captures keyboard and mouse together, so Overview disables
                                # the input-mode switcher and retains the saved mode.
                                self.assertFalse(control.isEnabled(), key)
                                self.assertIn('Wayland', page.reasons['input'].text())
                                continue
                            self.assertTrue(control.isEnabled(), key)
                            old_value = control.currentData()
                            QTest.mouseClick(control, Qt.MouseButton.LeftButton)
                            popup = control.view()
                            opened = popup.isVisible()
                            fixture.settle(self.app)
                            if platform_parts.WAYLAND:
                                # The compositor dismisses a grabbing popup opened by synthetic
                                # input (no input serial), so check that it opened.
                                self.assertTrue(opened, key)
                            else:
                                self.assertTrue(popup.isVisible(), key)
                            self.assertGreaterEqual(popup.model().rowCount(), 2)
                            self.save_state(popup.window(), f'{key}-popup-{suffix}')
                            QTest.keyClick(popup, Qt.Key.Key_Escape)
                            fixture.settle(self.app)
                            self.assertFalse(popup.isVisible(), key)
                            self.assertEqual(control.currentData(), old_value)

    def save_state(self, widget, name):
        if output := os.environ.get('BEAMER_OVERVIEW_SCROLL_FRAMES'):
            directory = Path(output)
            directory.mkdir(parents=True, exist_ok=True)
            self.assertTrue(widget.grab().save(str(directory / f'{name}.png')), name)

    # (3, 4, 5, 6) Interaction states

    def test_link_highlight_keeps_inner_padding_and_hugs_its_label(self):
        horizontal, vertical = tokens.STATE_PADDING
        for size in self.SIZES:
            page = self.show_overview(size)
            for link in self.links(page):
                words, arrow = link.findChildren(type(page.connection_words))
                self.assertEqual(arrow.text(), '›')
                text = words.geometry()
                box = link.rect()
                name = (size, link.objectName())
                self.assertGreaterEqual(text.left() - box.left(), horizontal, name)
                self.assertGreaterEqual(text.top() - box.top(), vertical - 1, name)
                self.assertGreaterEqual(box.bottom() - text.bottom(), vertical - 1, name)
                children = [child.geometry() for child in link.findChildren(type(words)) if child.isVisibleTo(link)]
                content_right = max(child.right() for child in children)
                self.assertGreaterEqual(box.right() - content_right, horizontal, name)
                # The fill is the label's box, not the row's spare width.
                self.assertLessEqual(link.width(), link.sizeHint().width(), name)

    def assert_padded_focus_ring(self, control):
        navigation = widgets.keyboard_navigation()
        self.addCleanup(navigation.set, False)
        QApplication.setActiveWindow(self.window)
        self.scroll_to_control(control)
        navigation.set(False)
        control.clearFocus()
        fixture.settle(self.app)
        self.assertFalse(control.hasFocus(), control.objectName())
        before = control.grab().toImage()
        control.setFocus(Qt.FocusReason.TabFocusReason)
        navigation.set(True)
        fixture.settle(self.app)
        self.assertTrue(widgets.focus_ring_visible(control), control.objectName())
        self.assertTrue(control.property('keyboard_ring'), control.objectName())
        after = control.grab().toImage()
        self.assertEqual(before.size(), after.size(), control.objectName())
        # Antialiasing can give unfocused text pixels close to the ring colour.
        padding = round(4 * after.devicePixelRatio())
        inner = after.rect().adjusted(padding, padding, -padding, -padding)
        self.assertEqual(before.copy(inner), after.copy(inner), control.objectName())
        signal = QColor(theme.colour('signal'))
        mid_x, mid_y = after.width() // 2, after.height() // 2
        for edge in ([(x, mid_y) for x in range(padding)],
                     [(x, mid_y) for x in range(after.width() - padding, after.width())],
                     [(mid_x, y) for y in range(padding)],
                     [(mid_x, y) for y in range(after.height() - padding, after.height())]):
            self.assertTrue(any(before.pixel(x, y) != after.pixel(x, y)
                                and near(after.pixelColor(x, y), signal, 30) for x, y in edge), control.objectName())

    def test_focus_draws_one_ring_with_padding(self):
        for appearance in ('light', 'dark'):
            page = self.show_overview((1024, 768), appearance)
            with self.subTest(appearance=appearance):
                self.assert_padded_focus_ring(page.connection_link)
                self.assert_padded_focus_ring(page.pair)

    def fill(self, control):
        image = control.grab().toImage()
        # Inside the border and clear of the centred words.
        return image.pixelColor(4, control.height() // 2).rgb()

    @staticmethod
    def styled_fill(control, state):
        """The button as its style sheet paints it in `state`. The offscreen platform never marks a
        button hovered (Qt checks the desktop pointer), so the state goes in through the option."""
        option = QStyleOptionButton()
        control.initStyleOption(option)
        option.state &= ~(QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_Sunken
                          | QStyle.StateFlag.State_Raised)
        option.state |= state
        image = QImage(control.size(), QImage.Format.Format_ARGB32)
        image.fill(QColor(theme.colour('panel')))
        painter = QPainter(image)
        try:
            control.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, control)
        finally:
            painter.end()
        return image.pixelColor(4, control.height() // 2).rgb()

    def test_pressed_differs_from_hover_and_hover_reads(self):
        flags = QStyle.StateFlag
        for appearance in ('light', 'dark'):
            page = self.show_overview((1024, 768), appearance)
            for control in (page.pair, page.controls['phones'], page.profile_manage):
                name = (appearance, control.objectName())
                rest = self.styled_fill(control, flags.State_Raised)
                hover = self.styled_fill(control, flags.State_Raised | flags.State_MouseOver)
                pressed = self.styled_fill(control, flags.State_Sunken | flags.State_MouseOver)
                # The hover fill, not only a 1 px border tint, and a pressed fill of its own.
                self.assertEqual(len({rest, hover, pressed}), 3, (name, hex(rest), hex(hover), hex(pressed)))
            # A link's fill follows its own hover mark, which a pointer on its words also sets.
            link = page.connection_link
            rest = self.fill(link)
            link.set_hovered(True)
            hover = self.fill(link)
            link.setDown(True)
            pressed = self.fill(link)
            link.setDown(False)
            link.set_hovered(False)
            self.assertEqual(len({rest, hover, pressed}), 3, (appearance, hex(rest), hex(hover), hex(pressed)))

    # (7) Readiness

    def test_readiness_has_padding_and_fits_with_the_profile_actions(self):
        horizontal, _vertical = tokens.STATE_PADDING
        capture_dir = os.environ.get('BEAMER_MAP160_EVIDENCE')
        with patch.object(self.window, '_grants_in', return_value=False):
            for appearance in ('light', 'dark'):
                for size in ((640, 720), (1004, 768), (640, 720)):
                    with self.subTest(appearance=appearance, size=size):
                        page = self.show_overview(size, appearance)
                        attention = page.attention
                        manage = page.profile_manage
                        column = page.layout.parentWidget()
                        alert_bounds = QRect(attention.mapTo(column, QPoint()), attention.size())
                        manage_bounds = QRect(manage.mapTo(column, QPoint()), manage.size())
                        if capture_dir:
                            destination = Path(capture_dir)
                            destination.mkdir(parents=True, exist_ok=True)
                            self.assertTrue(self.window.grab().save(
                                str(destination / f'overview-{appearance}-{size[0]}-readiness.png')))
                        self.assertTrue(attention.isVisibleTo(self.window))
                        self.assertTrue(manage.visibleRegion().contains(manage.rect()))
                        self.assertTrue(attention.visibleRegion().contains(attention.rect()))
                        self.assertEqual(alert_bounds.height(), manage_bounds.height())
                        if attention.parentWidget() is manage.parentWidget():
                            self.assertAlmostEqual(alert_bounds.center().y(), manage_bounds.center().y(), delta=1)
                            gap = alert_bounds.left() - manage_bounds.right() - 1
                            self.assertEqual(gap, page.rows['profile'].layout().spacing())
                        else:
                            self.assertLess(alert_bounds.bottom(), manage_bounds.top())
                        if size[0] == 640:
                            self.assertAlmostEqual(alert_bounds.center().y(), manage_bounds.center().y(), delta=1)
                            self.assertGreater(column.width() - alert_bounds.right() - 1, 0)
                        self.assertFalse(page.reasons['crossing'].isVisibleTo(self.window))
                        self.assertFalse(page.controls['crossing'].isEnabled())
                        self.assertEqual(page.controls['crossing'].accessibleDescription(),
                                         attention.toolTip())
                        words = page.attention_text
                        self.assertTrue(one_line(words), (words.text(), words.size().toTuple()))
                        self.assertGreaterEqual(words.x(), horizontal)
                        right = max(child.geometry().right() for child in (words, page.attention_chevron)
                                    if child.isVisibleTo(attention))
                        self.assertGreaterEqual(attention.width() - 1 - right, horizontal)
                        if page.attention_chevron.isVisibleTo(attention):
                            gap = page.attention_chevron.x() - words.geometry().right()
                            self.assertLessEqual(gap, 8)
            self.click(page.attention)
            self.assertEqual(self.window._page, 'readiness')

    def test_readiness_shows_the_full_input_warning_through_resizes(self):
        full = 'Fix input permissions in Readiness'
        minimum = self.window.minimumSize().toTuple()
        with patch.object(self.window, '_grants_in', return_value=False):
            for appearance in ('light', 'dark'):
                for size in ((1004, 768), (640, 720), minimum, (1004, 768)):
                    with self.subTest(appearance=appearance, size=size):
                        page = self.show_overview(size, appearance)
                        page.refresh()
                        fixture.settle(self.app)
                        self.assertEqual(self.window.size().toTuple(), size)
                        self.assertEqual(page.attention_text.text(), full)
                        self.assertTrue(one_line(page.attention_text))
                        self.assertTrue(page.attention_chevron.visibleRegion().contains(page.attention_chevron.rect()))
                        self.assertTrue(page.attention.visibleRegion().contains(page.attention.rect()))
                        self.assertEqual(page.attention.accessibleName(), full + ' ›')
                        self.assertEqual(page.attention.toolTip(), full)

    def test_readiness_wraps_a_long_translation_without_hiding_the_destination(self):
        full = 'Fix input permissions in Readiness'
        translated = ('Correct the permissions that allow Beamer to receive keyboard and mouse '
                      'input from the other computer by opening Readiness')
        with patch.object(self.window, '_grants_in', return_value=False), \
                patch('overview_page.tr', side_effect=lambda text: translated if text == full else text):
            for appearance in ('light', 'dark'):
                with self.subTest(appearance=appearance):
                    page = self.show_overview((640, 720), appearance)
                    page.refresh()
                    fixture.settle(self.app)
                    words = page.attention_text
                    self.assertEqual(words.text(), translated)
                    self.assertFalse(one_line(words))
                    self.assertGreaterEqual(words.height(), words.heightForWidth(words.width()))
                    self.assertTrue(words.visibleRegion().contains(words.rect()))
                    self.assertTrue(page.attention_chevron.visibleRegion().contains(page.attention_chevron.rect()))
                    self.assertTrue(page.attention.visibleRegion().contains(page.attention.rect()))
                    self.assertEqual(page.attention.accessibleName(), translated + ' ›')
                    self.assertEqual(page.attention.toolTip(), translated)

    # (8, 9) Captions and row heights

    def test_no_caption_wraps_when_its_row_has_room(self):
        for size in self.SIZES:
            page = self.show_overview(size)
            for key, words in page.captions.items():
                if words.isVisibleTo(self.window):
                    self.assertTrue(one_line(words), (size, key, words.text(), words.width()))
            self.assertTrue(one_line(page.connection_words), size)
            self.assertLessEqual(page.profile_manage.height(), page.profile_manage.sizeHint().height(), size)
            self.assertEqual(page.profile_manage.text().count('\n'), 0, size)
            room = page.profile_manage.width()
            self.assertGreaterEqual(room, page.profile_manage.sizeHint().width(), size)
            sidebar = self.window.sidebar
            for page_key, button in sidebar._buttons.items():
                self.assertEqual(button.heightForWidth(button.width()), 32, (size, page_key, button.width()))

    def test_sidebar_status_takes_at_most_two_lines(self):
        # Names wrap rather than truncate (test_layout_primitives); a three-word name must still
        # stop at two lines in every tier that shows it.
        sidebar = self.window.sidebar
        for size in ((680, 720), (1024, 768)):
            self.show_overview(size)
            sidebar.set_link('signal', 'Connected', 'Synthetic Editing Computer', 12, True)
            fixture.settle(self.app)
            self.assertLessEqual(sidebar.link_peer.text().count('\n'), 1, (size, sidebar.link_peer.text()))

    def test_wide_cards_align_and_fit_content(self):
        with patch.object(self.window, '_grants_in', return_value=False):
            for appearance in ('light', 'dark'):
                for size in ((1004, 768), (1100, 700), (1280, 800)):
                    with self.subTest(appearance=appearance, size=size):
                        page = self.show_overview(size, appearance)
                        page.refresh()
                        fixture.settle(self.app)
                        self.assertEqual(self.window.size().toTuple(), size)
                        stacks, heights, bands = {}, {}, {}
                        for key, card in page.groups.items():
                            if key in ('profile', 'computers') or not card.isVisibleTo(self.window):
                                continue
                            rect = QRect(card.mapTo(page.quick, QPoint()), card.size())
                            heading = page.headings[key].mapTo(page.quick, QPoint())
                            self.assertEqual(heading.x(), rect.left(), key)
                            if rect.width() < page.quick.width():
                                stacks.setdefault(rect.left(), []).append(rect)
                            natural = (card.heightForWidth(rect.width()) if card.hasHeightForWidth()
                                       else card.sizeHint().height())
                            heights[key] = (rect.height(), max(natural, card.minimumSizeHint().height()))
                            bands.setdefault(rect.top(), []).append(key)
                        self.assertTrue({'crossing', 'features', 'design', 'mobile'} <= heights.keys(), heights)
                        if size[0] == 1004:
                            print(f'Overview {appearance} {size}: rendered and content heights {heights}', flush=True)
                        for stack in stacks.values():
                            self.assertEqual(len({rect.right() for rect in stack}), 1)
                            self.assertEqual(min(rect.top() for rect in stack), 0)
                        for keys in bands.values():
                            expected = max(heights[key][1] for key in keys)
                            for key in keys:
                                self.assertAlmostEqual(heights[key][0], expected, delta=1, msg=key)

    # (10) Audio warning

    def test_audio_warning_shows_at_every_width_in_the_same_state(self):
        from test_overview_scrolled import automatic_audio_warning
        warning = tr(OUTPUT_LOST_STATUS)
        service = self.window.audio_service
        with automatic_audio_warning(service, warning):
            for size in self.SIZES:
                with self.subTest(size=size):
                    page = self.show_overview(size)
                    page.refresh()
                    reason = page.reasons['audio']
                    # A short or single-column page shows the status under the Computers card, where
                    # the first screen reaches it; otherwise it stays inline in the Audio card.
                    inline = reason.isVisibleTo(self.window)
                    shown = reason if inline else page.audio_status
                    self.assertNotEqual(inline, page.audio_status.isVisibleTo(self.window))
                    self.scroll_to_control(shown)
                    self.assertTrue(page.groups['audio'].isVisibleTo(self.window))
                    self.assert_control_in_view(shown)
                    self.assertEqual(reason.accessibleName(), warning)
                    if not inline:
                        self.assertEqual(shown.accessibleDescription(), warning)
                    self.assertEqual(' '.join(shown.text().split()), ' '.join(warning.split()))

    # (11) Scroll cue

    def test_overflow_shows_a_scroll_cue_at_rest(self):
        self.show_overview((640, 540))
        scroll = self.scroll_area()
        bar = scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        self.assertTrue(bar.isVisible())
        fixture.settle(self.app)
        bar._rest()
        image = bar.grab().toImage()
        ground = QColor(theme.colour('ground')).rgb()
        marks = sum(1 for x in range(image.width()) for y in range(image.height())
                    if image.pixelColor(x, y).rgb() != ground)
        self.assertGreater(marks, 0)
        self.assertLess(image.width(), 20)

    # (12) Gaps

    def test_computers_card_has_equal_gaps(self):
        for size in ((1024, 768), (1100, 700), (640, 720)):
            page = self.show_overview(size)
            base = page.panel.parentWidget()
            card = page.connection
            top = card.mapTo(base, card.rect().topLeft()).y()
            # A short or narrow page shows the audio status under the Computers card when audio
            # routing is on (55697e6b1); the gap to the next section then follows that line.
            last = page.audio_status if page.audio_status.isVisibleTo(self.window) else card
            bottom = last.mapTo(base, last.rect().bottomLeft()).y()
            node = page.node_switch.parentWidget()
            while node.parentWidget() is not base:
                node = node.parentWidget()
            above = top - node.geometry().bottom()
            following = page.fields if page.fields.isVisibleTo(self.window) else page.quick
            below = following.mapTo(base, following.rect().topLeft()).y() - bottom
            self.assertEqual(above, below, (size, above, below))


if __name__ == '__main__':
    unittest.main()
