"""A Windows desktop switch (sign-in, lock or UAC screen) ends the link; the input stays on that PC
and is taken again on the next link instead of coming home as a lost link (GitHub #65)."""

import unittest

from core import owner
from core.owner import Moved, Send
from core.tests.test_owner import MOVE, Clock, button, focuses, key, moved


class ResumeCase(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.o = owner.Owner("A", self.clock)
        self.o.link_up("B", True)
        self.o.go("B")
        self.o.accept("B", {"route": self.o.route})

    def test_only_a_windows_link_the_peer_closed_resumes(self):
        self.assertTrue(owner.resumes("windows", "closed"))
        for platform, kind in (("macos", "closed"), ("linux", "closed"), (None, "closed"),
                               ("windows", "stopped"), ("windows", "failed"), ("windows", "refused"),
                               ("windows", None)):
            with self.subTest(platform=platform, kind=kind):
                self.assertFalse(owner.resumes(platform, kind))

    def test_the_input_stays_on_the_pc_and_is_taken_again_on_its_next_link(self):
        route = self.o.route
        self.assertEqual(self.o.link_down("B", resume=True), [])
        self.assertEqual(self.o.on, "B")
        self.assertEqual(self.o.resuming, "B")
        self.assertEqual(self.o.input(MOVE), [])
        actions = self.o.link_up("B", True)
        self.assertIsNone(moved(actions))
        take = focuses(actions, "B")
        self.assertEqual(len(take), 1)
        self.assertEqual(take[0]["target"], "B")
        self.assertGreater(take[0]["route"], route)
        self.assertNotIn("edge", take[0])
        self.assertIsNone(self.o.resuming)
        self.assertEqual(self.o.accept("B", {"route": self.o.route}), [])
        self.assertEqual(self.o.input(MOVE), [Send("B", MOVE)])

    def test_both_switches_of_a_sign_in_keep_the_input_there(self):
        for _ in range(2):  # Default to Winlogon, then Winlogon back to Default
            self.assertEqual(self.o.link_down("B", resume=True), [])
            self.clock.now += owner.RESUME_WAIT / 2
            self.assertEqual(self.o.tick(), [])
            actions = self.o.link_up("B", True)
            self.assertIsNone(moved(actions))
            self.o.accept("B", {"route": self.o.route})
        self.assertEqual(self.o.on, "B")

    def test_presses_held_across_the_switch_are_not_released_on_the_new_desktop(self):
        self.o.input(key("keydown", "shift"))
        self.o.input(button("mousedown"))
        self.o.link_down("B", resume=True)
        self.assertEqual(self.o.input(key("keydown", "a")), [])
        actions = self.o.link_up("B", True)
        self.o.accept("B", {"route": self.o.route})
        for release in (key("keyup", "shift"), button("mouseup"), key("keyup", "a")):
            with self.subTest(release=release):
                self.assertNotIn(Send("B", release), actions)
                self.assertEqual(self.o.input(release), [])
        self.assertEqual(self.o.input(key("keydown", "b")), [Send("B", key("keydown", "b"))])

    def test_no_link_within_the_wait_comes_home_as_a_lost_link(self):
        self.o.link_down("B", resume=True)
        self.clock.now += owner.RESUME_WAIT
        self.assertEqual(self.o.deadline(), self.clock.now)
        found = moved(self.o.tick())
        self.assertEqual((found.to, found.left, found.why), (None, "B", "link_lost"))
        self.assertTrue(found.desktop_switch)
        self.assertIsNone(self.o.resuming)

    def test_a_failed_redial_comes_home_at_once(self):
        self.o.link_down("B", resume=True)
        self.assertEqual(self.o.resume_failed("C"), [])
        found = moved(self.o.resume_failed("B"))
        self.assertEqual((found.to, found.why), (None, "link_lost"))
        self.assertEqual(self.o.resume_failed("B"), [])

    def test_a_link_that_ends_again_without_resume_comes_home(self):
        self.o.link_down("B", resume=True)
        self.assertEqual(self.o.link_down("B", resume=True), [])
        self.assertEqual(moved(self.o.link_down("B")).why, "link_lost")

    def test_a_new_link_that_refuses_input_comes_home(self):
        self.o.link_down("B", resume=True)
        found = moved(self.o.link_up("B", False))
        self.assertEqual((found.to, found.why), (None, "link_lost"))

    def test_a_refused_retake_comes_home(self):
        self.o.link_down("B", resume=True)
        self.o.link_up("B", True)
        found = moved(self.o.refuse("B", {"route": self.o.route, "why": "not_allowed"}))
        self.assertEqual((found.to, found.why), (None, "not_allowed"))

    def test_going_home_or_elsewhere_while_waiting_sends_nothing_to_the_missing_link(self):
        self.o.link_down("B", resume=True)
        actions = self.o.go(None)
        self.assertEqual(moved(actions).why, "asked")
        self.assertEqual([a for a in actions if isinstance(a, Send)], [])
        self.assertIsNone(self.o.resuming)

        self.o.link_up("B", True)
        self.o.link_up("C", True)
        self.o.go("B")
        self.o.accept("B", {"route": self.o.route})
        self.o.link_down("B", resume=True)
        actions = self.o.go("C")
        self.assertEqual(focuses(actions, "B"), [])
        self.assertEqual(self.o.on, "C")
        self.assertEqual(moved(self.o.link_up("B", True)), None)
        self.assertEqual(self.o.on, "C")

    def test_a_link_lost_without_resume_still_comes_home_at_once(self):
        self.assertEqual(moved(self.o.link_down("B")).why, "link_lost")

    def test_a_retake_closed_before_its_answer_is_taken_again(self):
        self.o.link_down("B", resume=True)
        self.o.link_up("B", True)
        self.assertEqual(self.o.link_down("B", resume=True), [])
        self.assertEqual(self.o.resuming, "B")
        actions = self.o.link_up("B", True)
        self.assertIsNone(moved(actions))
        self.assertEqual(self.o.accept("B", {"route": self.o.route}), [])
        self.assertEqual(self.o.input(MOVE), [Send("B", MOVE)])
        self.clock.now += owner.TAKE_WAIT + owner.RESUME_WAIT
        self.assertIsNone(moved(self.o.tick()))

    def test_a_hand_over_still_waiting_for_its_answer_is_not_resumed(self):
        o = owner.Owner("A", self.clock)
        for peer in ("B", "C"):
            o.link_up(peer, True)
        o.go("B")
        o.accept("B", {"route": o.route})
        o.switch("B", {"route": o.route, "next": "C"})
        self.assertTrue(o._wait.chain)
        found = moved(o.link_down("B", resume=True))
        self.assertEqual((found.to, found.why), (None, "link_lost"))

    def test_no_clipboard_is_sent_while_waiting(self):
        self.o.link_down("B", resume=True)
        self.o.clipboard_changed()
        self.assertEqual(self.o.clipboard_pending(), [])


if __name__ == "__main__":
    unittest.main()
