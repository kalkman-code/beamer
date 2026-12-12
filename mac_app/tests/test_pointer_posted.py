"""A posted pointer move lands late: until it does, the posted point is where the pointer is."""

import unittest
from unittest import mock

import desktop_mac


class PostedPointerTests(unittest.TestCase):
    def setUp(self):
        self.server = [(100, 100)]
        self.enterContext(mock.patch.object(desktop_mac, "_server_cursor", side_effect=lambda: self.server[0]))
        self.enterContext(mock.patch.object(desktop_mac, "_pending", None))
        self.now = [10.0]
        self.enterContext(mock.patch.object(desktop_mac.time, "monotonic", side_effect=lambda: self.now[0]))

    def test_posted_point_answers_until_the_server_shows_it(self):
        desktop_mac.note_posted((106, 100))
        self.assertEqual(desktop_mac.cursor_position(), (106, 100))
        self.server[0] = (106, 100)
        self.assertEqual(desktop_mac.cursor_position(), (106, 100))
        self.assertIsNone(desktop_mac._pending)

    def test_back_to_back_moves_keep_every_step(self):
        desktop_mac.note_posted((105, 100))
        desktop_mac.note_posted((110, 100))
        # The server has applied only the first move: the newest posted point still answers.
        self.server[0] = (105, 100)
        self.assertEqual(desktop_mac.cursor_position(), (110, 100))

    def test_own_pointer_motion_or_a_lost_post_ends_the_answer(self):
        desktop_mac.note_posted((106, 100))
        self.server[0] = (300, 300)
        self.assertEqual(desktop_mac.cursor_position(), (300, 300))
        self.server[0] = (100, 100)
        desktop_mac.note_posted((106, 100))
        self.now[0] += desktop_mac.PENDING_SECONDS
        self.assertEqual(desktop_mac.cursor_position(), (100, 100))

    def test_placement_behind_a_pending_move_is_posted_not_warped(self):
        desktop_mac.note_posted((106, 100))
        with mock.patch("input_injector_mac.place_pointer") as place, \
                mock.patch.object(desktop_mac.Quartz, "CGWarpMouseCursorPosition") as warp:
            desktop_mac.set_cursor_position(120, 100)
        place.assert_called_once_with(120, 100)
        warp.assert_not_called()


if __name__ == "__main__":
    unittest.main()
