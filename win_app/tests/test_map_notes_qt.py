
import itertools
import unittest
from unittest import mock

import app_config
import test_crossing_page_parity as fixture
import theme
from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QContextMenuEvent, QFontMetrics, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QStyle, QStyleOptionButton, QWidget

from core import i18n
from core.physical_displays import MeasuredRect
from diagram import AtlasCanvas

OWN, PEER = "own", "peer"


def screens(count):
    return {str(index): dict(x=index * 1920, y=0, w=1920, h=1080) for index in range(count)}


class LockButtons(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        self.addCleanup(theme.apply_ui_text, text_size="standard")
        self.locked = set()
        self.host = QWidget()
        self.addCleanup(self.host.deleteLater)
        self.canvas = AtlasCanvas()
        self.canvas.setParent(self.host)
        self.canvas.locked_at = lambda machine, display: (
            (machine, display) in self.locked if display is not None
            else any(key[0] == machine for key in self.locked))
        self.canvas.on_toggle_lock = self.toggle
        self.canvas.set_arranging(True)
        self.canvas.setFixedSize(960, 390)
        self.host.resize(960, 390)
        self.show(2)

    def toggle(self, machine, display):
        self.locked ^= {(machine, display)}
        self.canvas.refresh_padlocks()

    def show(self, count, *, stacked=False):
        own = dict(x=0, y=0, w=192 * count, h=108, displays=screens(count))
        if stacked:
            own.update(w=192, h=108 * count,
                       displays={str(i): dict(x=0, y=1080 * i, w=1920, h=1080) for i in range(count)})
        self.canvas.set_tiles({
            OWN: own,
            PEER: dict(x=0 if stacked else own["w"], y=own["h"] if stacked else 0,
                       w=172, h=111, displays=screens(1))},
            {OWN: "This PC", PEER: "MacBook Pro"},
            {OWN: {"linked": True}, PEER: {"linked": True, "state": "edge", "crosses": True}}, PEER, own_id=OWN)
        self.host.show()
        self.canvas.render(QImage(self.canvas.size(), QImage.Format.Format_ARGB32))

    def button(self, machine, display):
        return self.canvas.padlocks[machine, display]

    def test_the_lock_is_centred_under_the_name_in_easy_and_advanced(self):
        for advanced in (False, True):
            for size in ("standard", "larger"):
                with self.subTest(advanced=advanced, size=size):
                    theme.apply_ui_text(text_size=size)
                    self.canvas.set_advanced_edges(advanced)
                    self.show(2)
                    for key, screen in (((OWN, "0"), self.canvas.display_rect(OWN, "0")),
                                        ((OWN, "1"), self.canvas.display_rect(OWN, "1")),
                                        ((PEER, "0"), self.canvas.tile_rect(PEER))):
                        button = self.button(*key)
                        box = QRectF(button.geometry())
                        self.assertTrue(button.isVisible())
                        self.assertGreaterEqual(box.width(), 28)
                        self.assertAlmostEqual(box.center().x(), screen.center().x(), delta=1)
                        self.assertGreaterEqual(box.top(), self.canvas.screen_label_rects[key].bottom())
                        self.assertTrue(screen.contains(box))

    def test_a_click_locks_and_a_click_unlocks(self):
        for advanced in (False, True):
            with self.subTest(advanced=advanced):
                self.canvas.set_advanced_edges(advanced)
                button = self.button(OWN, "0")
                self.assertTrue(button.isVisible())
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                self.assertEqual(self.locked, {(OWN, "0")})
                self.assertTrue(button.locked)
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                self.assertEqual(self.locked, set())

    def test_the_keyboard_reaches_every_lock_after_the_map(self):
        order, item = [], self.canvas.nextInFocusChain()
        while item is not self.canvas:
            order.append(item)
            item = item.nextInFocusChain()
        locks = [self.button(OWN, "0"), self.button(OWN, "1"), self.button(PEER, "0")]
        self.assertEqual([item for item in order if item in locks], locks)
        self.assertTrue(all(lock.focusPolicy() == Qt.FocusPolicy.StrongFocus for lock in locks))
        for key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            with self.subTest(key=key):
                before = set(self.locked)
                QTest.keyClick(self.button(OWN, "1"), key)
                self.assertNotEqual(self.locked, before)

    def test_a_screen_reader_hears_what_the_button_will_do(self):
        self.assertTrue(self.button(OWN, "1").isVisible())
        self.assertEqual(self.button(OWN, "1").accessibleName(), "Lock Screen 2 on This PC")
        self.toggle(OWN, "1")
        self.assertEqual(self.button(OWN, "1").accessibleName(), "Unlock Screen 2 on This PC")

    def test_a_small_screen_has_no_lock_but_its_menu_does(self):
        self.canvas.setFixedSize(300, 120)
        self.show(3)
        self.assertFalse(self.button(OWN, "0").isVisible())
        import easy_edge_popover
        with mock.patch.object(easy_edge_popover, "build_tile_context_menu") as build:
            centre = self.canvas.display_rect(OWN, "1").center().toPoint()
            self.app.sendEvent(self.canvas, QContextMenuEvent(QContextMenuEvent.Reason.Mouse, centre, QPoint()))
            self.assertTrue(build.call_args.kwargs["can_toggle_lock"])
            build.call_args.kwargs["on_toggle_lock"]()
        self.assertEqual(self.locked, {(OWN, "1")})
        said = []
        self.canvas.on_announce = said.append
        self.assertTrue(self.canvas._locked(OWN, "1"))
        self.assertEqual(said[-1:], ["This screen is locked. Right-click it to unlock it."])

    def test_the_menu_key_opens_the_selected_computers_menu(self):
        import easy_edge_popover
        with mock.patch.object(easy_edge_popover, "build_tile_context_menu") as build:
            self.app.sendEvent(self.canvas, QContextMenuEvent(QContextMenuEvent.Reason.Keyboard, QPoint(1, 1), QPoint()))
        self.assertTrue(build.called)
        self.assertEqual(build.call_args.kwargs["machine_label"], "MacBook Pro")

    def test_menu_key_on_a_padlock_targets_its_own_screen(self):
        import easy_edge_popover
        button = self.button(OWN, "1")
        button.setFocus()
        self.app.processEvents()
        with mock.patch.object(easy_edge_popover, "build_tile_context_menu") as build:
            self.app.sendEvent(button, QContextMenuEvent(QContextMenuEvent.Reason.Keyboard, QPoint(), QPoint()))
            build.call_args.kwargs["on_toggle_lock"]()
        self.assertEqual(self.locked, {(OWN, "1")})

    def test_menu_key_on_a_focused_edge_targets_the_same_screen(self):
        import easy_edge_popover
        self.canvas.setFixedSize(300, 120)
        self.show(3)
        self.canvas.set_advanced_edges(True)
        self.canvas.set_segment_focus(("segment", "2", "top", 0))
        with mock.patch.object(easy_edge_popover, "build_tile_context_menu") as build:
            self.app.sendEvent(self.canvas, QContextMenuEvent(QContextMenuEvent.Reason.Keyboard, QPoint(), QPoint()))
            build.call_args.kwargs["on_toggle_lock"]()
        self.assertEqual(self.locked, {(OWN, "2")})

    def test_locks_never_cover_words_numbers_or_the_grip(self):
        shown = 0
        for count, width, size in itertools.product((1, 2, 3), (380, 640, 960), ("standard", "larger")):
            with self.subTest(count=count, width=width, size=size):
                theme.apply_ui_text(text_size=size)
                self.canvas.setFixedSize(width, 390)
                self.show(count)
                locks = [QRectF(button.geometry()) for button in self.canvas.padlocks.values() if button.isVisible()]
                shown += len(locks)
                words = [*self.canvas.screen_title_rects.values(), *self.canvas.screen_label_rects.values(),
                         *(row[-1] for row in self.canvas.display_number_rects),
                         *filter(None, (self.canvas._resize_grip_rect(key) for key in (OWN, PEER)))]
                for lock, word in itertools.product(locks, words):
                    self.assertFalse(lock.intersects(word), (lock, word))
        self.assertGreater(shown, 20)

    def test_assigned_computer_names_have_room_below_the_locks(self):
        self.canvas.display_peer_labels = {"0": "Wintergarten-Arbeitsplatz"}
        for width in (480, 640, 960):
            with self.subTest(width=width):
                self.canvas.setFixedSize(width, 360)
                self.show(2)
                screen = self.canvas.display_rect(OWN, "0").adjusted(2, 2, -2, -2)
                label = screen.adjusted(26, screen.height() - 20, -6, -4)
                button = self.button(OWN, "0")
                if width == 960:
                    self.assertTrue(button.isVisible())
                if button.isVisible():
                    self.assertFalse(QRectF(button.geometry()).intersects(label))

    def test_wrap_labels_clear_the_controls_numbers_and_screen_names(self):
        self.canvas.display_peer_labels = {"0": "Wintergarten-Arbeitsplatz"}
        for count, stacked, width, size in ((1, False, 380, "standard"), (2, False, 480, "larger"),
                                            (2, True, 640, "larger"), (2, False, 960, "standard")):
            theme.apply_ui_text(text_size=size)
            self.canvas.setFixedSize(width, 390)
            self.show(count, stacked=stacked)
            for side in ("top", "bottom", "left", "right"):
                with self.subTest(count=count, stacked=stacked, width=width, size=size, side=side):
                    self.canvas.states[PEER]["wraps"] = [side]
                    self.canvas.render(QImage(self.canvas.size(), QImage.Format.Format_ARGB32))
                    occupied = [*(QRectF(b.geometry()) for b in self.canvas.padlocks.values() if b.isVisible()),
                                *self.canvas.screen_title_rects.values(), *self.canvas.screen_label_rects.values(),
                                *(row[-1] for row in self.canvas.display_number_rects)]
                    if count > 1:
                        screen = self.canvas.display_rect(OWN, "0").adjusted(2, 2, -2, -2)
                        occupied.append(screen.adjusted(26, screen.height() - 20, -6, -4))
                    self.assertTrue(self.canvas.wrap_marks)
                    if width == 960:
                        self.assertTrue(self.canvas.wrap_label_rects)
                    for _side, _text, box in self.canvas.wrap_label_rects:
                        for other in occupied:
                            self.assertFalse(box.intersects(other), (box, other))

    def test_narrow_map_keeps_resistance_labels_clear_of_screen_numbers_and_each_other(self):
        self.addCleanup(i18n.install, i18n.language())
        i18n.install("es")
        theme.apply_ui_text(text_size="larger")
        editor = self.canvas.resistance_editor = mock.Mock(resistance_editing=True, resistance_selection=set())
        editor.resistance_value.side_effect = lambda key: 120 if PEER in key else None
        self.canvas.display_peer_labels = {"0": "Wintergarten-Arbeitsplatz", "1": "Kitchen"}
        for count, width in ((2, 480), (3, 380), (3, 300), (4, 300)):
            with self.subTest(count=count, width=width):
                self.canvas.setFixedSize(width, 360)
                self.show(count)
                self.check_resistance_labels(count)
        for count in (2, 3):
            with self.subTest(stacked=count):
                self.show(count, stacked=True)
                self.check_resistance_labels(count)

    def check_resistance_labels(self, count):
        occupied = [*self.canvas.screen_title_rects.values(), *self.canvas.screen_label_rects.values(),
                    *(row[-1] for row in self.canvas.display_number_rects),
                    *(QRectF(b.geometry()) for b in self.canvas.padlocks.values() if b.isVisible())]
        painter = mock.Mock()
        painter.fontMetrics.side_effect = lambda: QFontMetrics(painter.setFont.call_args.args[0])
        painter.setFont(theme.font(theme.TYPE["small"], 600))
        self.canvas._paint_resistance(painter)
        self.assertEqual(painter.drawText.call_count, count)
        for call in painter.drawText.call_args_list:
            box = call.args[0]
            self.assertTrue(self.canvas.rect().contains(box.toAlignedRect()))
            self.assertFalse(any(box.intersects(other) for other in occupied))
            occupied.append(box)


class SmallWindow(unittest.TestCase):
    setUp = fixture.CrossingPageParityTests.setUp
    tearDown = fixture.CrossingPageParityTests.tearDown
    _stop_patches = fixture.CrossingPageParityTests._stop_patches
    _close_window = fixture.CrossingPageParityTests._close_window
    _open_window = fixture.CrossingPageParityTests._open_window

    def arrange(self, count):
        window = self.window
        settings = app_config.load_settings(self.path)
        own, (mac, other) = settings["machine_id"], [peer["id"] for peer in self.peers]
        settings["layout"] = {
            own: dict(x=0, y=0, w=384, h=108, displays=screens(2)),
            mac: dict(x=384, y=0, w=139, h=90, displays=screens(1)),
            other: dict(x=-150, y=0, w=150, h=84, displays=screens(1))}
        next(peer for peer in settings["peers"] if peer["id"] == other)["left_out"] = count == 3
        app_config.write_settings(self.path, settings)
        window._read_crossing()
        window._reflect_ways()

    def test_the_map_has_room_to_move_screens_at_1280_by_720(self):
        window, canvas = self.window, self.window.atlas_canvas
        self.addCleanup(theme.apply_ui_text, text_size="standard")
        for size, count in itertools.product(("standard", "larger"), (3, 4)):
            with self.subTest(size=size, count=count):
                theme.apply_ui_text(text_size=size, app=self.app, windows=[window])
                window.resize(1280, 720)
                self.arrange(count)
                fixture.settle(window)
                view = window.crossing_deck_scroll.viewport()
                bottom = canvas.mapTo(view, QPoint(0, canvas.height())).y()
                self.assertLessEqual(bottom, view.height(), "the whole map must be in view")
                self.assertGreaterEqual(canvas.height(), 370)
                boxes = [box for key in canvas.tiles if key not in canvas.shelf_ids for box in canvas._screen_rects(key)]
                self.assertEqual(len(boxes), count)
                self.assertGreaterEqual(min(box.left() for box in boxes), 80)
                self.assertGreaterEqual(canvas.width() - max(box.right() for box in boxes), 80)
                self.assertGreaterEqual(min(box.top() for box in boxes), 40)
                self.assertGreaterEqual(canvas.height() - max(box.bottom() for box in boxes), 40)
                canvas.render(QImage(canvas.size(), QImage.Format.Format_ARGB32))
                self.assertEqual(sum(button.isVisible() for button in canvas.padlocks.values()), count)

    def test_the_smallest_window_still_fits_the_map(self):
        window, canvas = self.window, self.window.atlas_canvas
        window.resize(640, 540)
        self.arrange(4)
        fixture.settle(window)
        self.assertGreaterEqual(canvas.height(), 288)
        self.assertLessEqual(canvas.height(), window.crossing_deck_scroll.viewport().height())
        self.assertEqual(window.crossing_deck_scroll.horizontalScrollBar().maximum(), 0)

    def test_long_map_buttons_fit_their_painted_area_at_large_text(self):
        window = self.window
        self.addCleanup(theme.apply_ui_text, text_size="standard")
        self.addCleanup(i18n.install, i18n.language())
        i18n.install("de")
        buttons = (window.identify_button, window.fit_map_button, window.match_real_sizes_button)
        for button in buttons:
            button.setText(i18n.tr(button.text()))
        theme.apply_ui_text(text_size="larger", app=self.app, windows=[window])
        self.arrange(4)
        for width in (640, 800, 1280):
            window.resize(width, 650)
            fixture.settle(window)
            view = window.crossing_deck_scroll.viewport()
            self.assertEqual(window.crossing_deck_scroll.horizontalScrollBar().maximum(), 0)
            for button in buttons:
                with self.subTest(width=width, text=button.text()):
                    option = QStyleOptionButton()
                    button.initStyleOption(option)
                    content = button.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, button)
                    flags = int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap)
                    bounds = button.fontMetrics().boundingRect(content, flags, button.text())
                    self.assertLessEqual(bounds.width(), content.width() + 1)
                    self.assertLessEqual(bounds.height(), content.height() + 1)
                    self.assertLessEqual(button.mapTo(view, QPoint(button.width(), 0)).x(), view.width())

    def test_matching_sizes_says_what_happened_beside_the_button(self):
        window, page = self.window, self.window.crossing_page
        note = page.match_sizes_note
        self.assertFalse(note.isVisibleTo(page))
        settings = app_config.load_settings(self.path)
        own, (mac, other) = settings["machine_id"], [peer["id"] for peer in self.peers]
        settings["layout"] = {
            own: dict(x=0, y=0, w=113, h=47, displays=screens(1)),
            mac: dict(x=113, y=0, w=73, h=47, displays={"0": dict(x=0, y=0, w=1728, h=1117, mm_w=344, mm_h=223)}),
            other: dict(x=-100, y=0, w=100, h=47)}
        app_config.write_settings(self.path, settings)
        window._read_crossing()
        window.match_real_sizes_button.click()
        fixture.settle(window)
        self.assertTrue(note.isVisibleTo(page))
        self.assertIn("This PC, Screen 1", note.text())
        self.assertIn("resolution", note.text())
        self.assertIn("Desktop PC", note.text())
        self.assertNotIn("MacBook Pro", note.text())
        button = window.match_real_sizes_button
        self.assertLess(note.mapTo(page, QPoint()).y() - button.mapTo(page, QPoint(0, button.height())).y(), 40)
        self.assertLess(note.mapTo(page, QPoint()).y(), window.atlas_canvas.mapTo(page, QPoint()).y())

    def test_a_new_resolution_reshapes_the_map_in_the_window_at_once(self):
        window = self.window
        own = window._config.machine_id
        for width, height in ((3440, 1440), (3840, 2160)):
            window._own_display_map = {"0": MeasuredRect(0, 0, width, height, 0, 0, width, height, "win:lg")}
            with mock.patch.object(window, "_refresh_own_displays"):
                window._displays_changed()
            fixture.settle(window)
        box = window.atlas_canvas.tile_rect(own)
        self.assertAlmostEqual(box.width() / box.height(), 16 / 9, delta=.05)


if __name__ == "__main__":
    unittest.main()
