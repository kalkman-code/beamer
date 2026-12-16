import os
import unittest

try:
    from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget
except ImportError:  # PySide6 is only in the Windows venv
    QApplication = None


@unittest.skipIf(QApplication is None, "needs PySide6")
class MotionTest(unittest.TestCase):
    def setUp(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self.app = QApplication.instance() or QApplication([])
        import motion

        self.motion = motion
        self.real_reduced = motion.reduced
        motion.reduced = lambda: False
        self.window = QWidget()
        column = QVBoxLayout(self.window)
        self.row = QWidget()
        inner = QVBoxLayout(self.row)
        inner.addWidget(QLabel("A row that slides"))
        column.addWidget(self.row)
        column.addStretch(1)
        self.window.resize(300, 200)

    def tearDown(self):
        self.motion.reduced = self.real_reduced
        self.window.close()

    def finish(self, owner, key):
        animation = self.motion._runs(owner).get(key)
        self.assertIsNotNone(animation)
        animation.setCurrentTime(animation.duration())

    def test_nothing_moves_while_the_window_is_hidden(self):
        self.motion.set_shown(self.row, False)
        self.assertTrue(self.row.isHidden())
        self.assertFalse(self.motion.running(self.row, "shown"))

    def test_nothing_moves_under_reduced_motion(self):
        self.window.show()
        self.motion.reduced = lambda: True
        self.motion.set_shown(self.row, False)
        self.assertTrue(self.row.isHidden())
        self.assertIsNone(self.row.graphicsEffect())

    def test_a_row_slides_shut_and_its_cap_comes_off(self):
        self.window.show()
        self.motion.set_shown(self.row, False)
        self.assertFalse(self.row.isHidden(), "still on its way out")
        self.assertFalse(self.motion.target_shown(self.row))
        self.finish(self.row, "shown")
        self.assertTrue(self.row.isHidden())
        self.assertEqual(self.row.maximumHeight(), self.motion.QWIDGETSIZE_MAX)
        self.assertTrue(self.row.layout().isEnabled())
        self.assertIsNone(self.row.graphicsEffect())

    def test_a_change_of_mind_turns_the_row_round(self):
        self.window.show()
        self.motion.set_shown(self.row, False)
        self.motion.set_shown(self.row, True)
        self.finish(self.row, "shown")
        self.assertFalse(self.row.isHidden())
        self.assertEqual(self.row.maximumHeight(), self.motion.QWIDGETSIZE_MAX)

    def test_the_ring_slides_to_the_new_choice(self):
        first, second = QWidget(self.window), QWidget(self.window)
        first.setGeometry(10, 10, 40, 40)
        second.setGeometry(100, 10, 40, 40)
        ring = self.motion.Ring(self.window, lambda widget: widget.rect(), "#ffffff", 4)
        ring.follow(first)
        self.window.show()
        ring.follow(second)
        self.assertEqual(ring.current().x(), 10)
        self.finish(ring, "ring")
        self.assertEqual(ring.current().x(), 100)

    def test_the_diagram_lands_on_its_side_at_once_before_the_window_opens(self):
        import diagram

        def mac(side):
            return [{"key": "b", "label": "Mac", "side": side, "methods": ["edge"], "parts": [], "corner": "top_left",
                     "chosen": True}]

        picture = diagram.ArrangementDiagram(self.window)
        picture.set_machines(mac("left"), "Right Ctrl", "hold", False)
        picture.set_machines(mac("top"), "Right Ctrl", "hold", True)
        self.assertEqual(picture._places["b"][0], 90.0)
        self.assertEqual(picture._marks[("edge", "b", "top")], 1.0)
        self.assertEqual(picture._marks[("edge", "b", "left")], 0.0)
        self.assertEqual(picture._marks[("cap",)], 1.0)
        self.assertIn("hold Right Ctrl", picture.accessibleDescription())

    def test_delayed_frame_past_deadline_snaps_and_finishes_on_same_drain(self):
        from unittest.mock import patch

        self.window.show()
        self.app.processEvents()
        now = [100.0]
        with patch.object(self.motion.time, "monotonic", side_effect=lambda: now[0]):
            self.motion.set_shown(self.row, False, started_at=now[0])
            animation = self.motion._runs(self.row).get("shown")
            self.assertIsNotNone(animation)
            # Simulate a lagging Qt animation tick arriving after the 200 ms deadline.
            now[0] += (self.motion.DURATION + 20) / 1000.0
            animation.setCurrentTime(80)
            self.assertEqual(self.row.maximumHeight(), 0)
            self.app.processEvents()
        self.assertTrue(self.row.isHidden())
        self.assertFalse(self.motion.running(self.row, "shown"))
        self.assertEqual(self.row.maximumHeight(), self.motion.QWIDGETSIZE_MAX)

    def test_column_fit_skips_duplicate_slide_follows_while_already_awaited(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QScrollArea
        import kvm_bridge_win

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        column = QWidget()
        layout = QVBoxLayout(column)
        row = QWidget()
        row_layout = QVBoxLayout(row)
        row_layout.addWidget(QLabel("Sliding card"))
        layout.addWidget(row)
        layout.addStretch(1)
        scroll.setWidget(column)
        scroll.resize(400, 300)
        column_fit = kvm_bridge_win.ColumnFit(scroll, column)
        scroll.show()
        self.app.processEvents()
        column_fit.fit()
        try:
            with patch.object(column_fit, "_activate_above", wraps=column_fit._activate_above) as activate:
                self.motion.set_shown(row, False)
                self.assertEqual(activate.call_count, 1)
                # Repeated LayoutRequest / ensure_fit passes while already awaiting the slide
                # must not re-activate layouts when the height has not changed.
                column_fit._last_fit_size = None
                column_fit.ensure_fit()
                column_fit._slide_frame()
                self.assertEqual(activate.call_count, 1)
                # Moving to a new frame height still follows immediately.
                animation = self.motion._runs(row).get("shown")
                self.assertIsNotNone(animation)
                animation.setCurrentTime(100)
                self.assertGreaterEqual(activate.call_count, 2)
                self.finish(row, "shown")
        finally:
            scroll.close()


if __name__ == "__main__":
    unittest.main()
