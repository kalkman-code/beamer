
import unittest
from types import SimpleNamespace

from links_rig import B, Rig


class EdgeAfterStoppedDrag(unittest.TestCase):
    def setUp(self):
        self.rig = Rig(cursor=(0, 500))
        self.sender = self.rig.sender
        self.rig.desktop.button_down = lambda name: name in self.sender._buttons_held
        self.crosses = False
        self.carrying = True
        self.sender.file_drag = SimpleNamespace(
            capture=lambda: self.carrying and bool(self.sender._buttons_held),
            cross=lambda *_args: self.crosses, handing_off=False,
            service=SimpleNamespace(source_input=lambda _message: None, source_home=lambda: None,
                                    capable=lambda _peer: self.crosses))

    def push(self):
        for _ in range(4):
            self.sender.on_motion(-30, 0)

    def drag_to_the_edge_and_let_go(self):
        self.sender.on_button("left", True)
        self.push()
        self.assertFalse(self.sender.redirecting)
        self.sender.on_button("left", False)
        self.assertFalse(self.sender.redirecting)

    def test_a_file_the_other_computer_cannot_take_leaves_the_edge_working(self):
        self.drag_to_the_edge_and_let_go()
        self.push()
        self.assertTrue(self.sender.redirecting)
        self.assertEqual(self.sender.owner, B)

    def test_a_file_let_go_during_the_handoff_leaves_the_edge_working(self):
        self.crosses = True
        self.drag_to_the_edge_and_let_go()
        self.push()
        self.assertTrue(self.sender.redirecting)

    def test_letting_go_does_not_keep_the_push_made_by_the_drag(self):
        self.drag_to_the_edge_and_let_go()
        self.sender.on_motion(-30, 0)
        self.assertFalse(self.sender.redirecting)

    def test_a_refused_move_leaves_the_edge_working(self):
        self.carrying = False
        go, self.sender._go = self.sender._go, lambda *_args, **_kwargs: False
        self.push()
        self.assertFalse(self.sender.redirecting)
        self.sender._go = go
        self.push()
        self.assertTrue(self.sender.redirecting)


if __name__ == "__main__":
    unittest.main()
