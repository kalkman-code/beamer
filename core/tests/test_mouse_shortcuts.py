"""Physical-source shortcuts, with real ownership and GUI-free app decisions."""

import unittest
from types import SimpleNamespace as NS

from core import ignored, owner, protocol, ways
from core.tests.app_methods import load_methods


class MouseShortcuts(unittest.TestCase):
    def gate(self):
        from core.mouse_shortcuts import MouseShortcuts
        return MouseShortcuts()

    def test_disabled_and_home_buttons_pass_whole_presses(self):
        gate = self.gate()
        for button in ("back", "forward", "middle", "left"):
            for down in (True, False):
                self.assertIsNone(gate.button(button, down, away=True))
                self.assertIsNone(gate.button(button, down, away=False, back=True, forward=True))

    def test_independent_actions_consume_their_release(self):
        for button, options, action in (("back", {"back": True}, "home"),
                                         ("forward", {"forward": True}, "next")):
            gate = self.gate()
            self.assertEqual(gate.button(button, True, away=True, **options), action)
            self.assertEqual(gate.button(button, False, away=True, **options), "consume")
            self.assertIsNone(gate.button(button, False, away=True, **options))
            other = "forward" if button == "back" else "back"
            self.assertIsNone(gate.button(other, True, away=True, **options))

    def test_new_press_rearms_after_portal_capture_ended_before_release(self):
        for button, options, action in (("back", {"back": True}, "home"),
                                         ("forward", {"forward": True}, "next")):
            gate = self.gate()
            self.assertEqual(gate.button(button, True, away=True, **options), action)
            # Home ends Wayland capture; the user's release is outside that capture.
            self.assertEqual(gate.button(button, True, away=True, **options), action)
            self.assertEqual(gate.button(button, False, away=False), "consume")

    def test_new_home_press_after_a_missed_release_keeps_its_own_release_local(self):
        gate = self.gate()
        self.assertEqual(gate.button("back", True, away=True, back=True), "home")
        self.assertIsNone(gate.button("back", True, away=False, back=True))
        self.assertIsNone(gate.button("back", False, away=False, back=True))

    def test_release_stays_reserved_after_home_disconnect_disable_or_split_change(self):
        gate = self.gate()
        self.assertEqual(gate.button("back", True, away=True, back=True), "home")
        self.assertEqual(gate.button("back", False, away=False), "consume")
        self.assertIsNone(gate.button("back", True, away=False))

    def test_unmatched_release_from_a_home_press_never_becomes_a_shortcut(self):
        gate = self.gate()
        self.assertIsNone(gate.button("back", True, away=False, back=True))
        self.assertIsNone(gate.button("back", False, away=True, back=True))

    def test_home_uses_physical_owner_after_an_onward_handover_and_releases_held_input(self):
        o = owner.Owner("source", lambda: 1000.0)
        for peer in ("middle", "far"):
            o.link_up(peer, True)
        o.go("middle")
        o.accept("middle", {"route": o.route})
        o.go("far")
        o.accept("far", {"route": o.route})
        o.input({"type": "mousedown", "data": {"button": "left"}})
        gate = self.gate()
        self.assertEqual(gate.button("back", True, away=o.away, back=True), "home")
        sent = [a.message for a in o.go(None) if isinstance(a, owner.Send)]
        self.assertEqual(sent[0], {"type": "mouseup", "data": {"button": "left"}})
        self.assertEqual(sent[1]["data"]["target"], "source")
        self.assertIsNone(o.on)
        self.assertEqual(o.input({"type": "mouseup", "data": {"button": "left"}}), [])


class AppDecisions(unittest.TestCase):
    def app(self, platform):
        from core.mouse_shortcuts import MouseShortcuts
        path, cls = (("mac_app/bridge.py", "KVMController") if platform == "mac"
                     else ("win_app/sender.py", "LinkSender"))
        methods = load_methods(path, cls, ("_mouse_shortcut",), {"protocol": protocol})
        app = methods()
        app.mouse_shortcuts = MouseShortcuts()
        app.pointer_redirecting = True
        app.cfg = NS(mouse_back_home=True, mouse_forward_cycle=True)
        app._setting = lambda key, fallback: getattr(app.cfg, key, fallback)
        app._cycle_target = lambda **kwargs: "next-peer" if platform == "mac" else b"next-peer"
        app.moves = []
        app.set_redirecting = lambda value, **kwargs: app.moves.append((value, kwargs))
        return app

    def test_both_apps_consume_both_edges_and_go_home_without_forwarding(self):
        for platform in ("mac", "pc"):
            with self.subTest(platform=platform):
                app = self.app(platform)
                self.assertTrue(app._mouse_shortcut("back", True))
                app.pointer_redirecting = False
                app.cfg.mouse_back_home = False
                self.assertTrue(app._mouse_shortcut("back", False))
                self.assertEqual([value for value, _ in app.moves], [False])

    def test_keyboard_only_keeps_both_buttons_local_on_both_apps(self):
        for platform in ("mac", "pc"):
            app = self.app(platform)
            app.pointer_redirecting = False
            for name in ("back", "forward"):
                self.assertFalse(app._mouse_shortcut(name, True))
                self.assertFalse(app._mouse_shortcut(name, False))
            self.assertEqual(app.moves, [])

    def test_forward_chooses_next_mode_without_mutating_keyboard_choice(self):
        for platform in ("mac", "pc"):
            app = self.app(platform)
            modes = []
            app._cycle_target = lambda **kwargs: modes.append(kwargs) or "next-peer"
            self.assertTrue(app._mouse_shortcut("forward", True))
            self.assertTrue(app._mouse_shortcut("forward", False))
            self.assertEqual(modes, [{"mode": "next"}])
            self.assertEqual(app.moves[0][0], True)
            self.assertEqual(app.moves[0][1]["peer"], "next-peer")

    def test_real_cycle_decisions_skip_offline_and_refused_peers_then_include_home(self):
        peers = [protocol.id_text(bytes([n]) * 16) for n in range(1, 5)]
        for platform in ("mac", "pc"):
            path, cls = (("mac_app/bridge.py", "KVMController") if platform == "mac"
                         else ("win_app/sender.py", "LinkSender"))
            app = load_methods(path, cls, ("_cycle_target",), {"ways": ways, "protocol": protocol})()
            order_modes, announcements = [], []
            order = lambda mode=None: order_modes.append(mode) or peers + [None]
            app.cfg = NS(crossing={"shortcut_goes_to": "ticked"})
            app._setting = lambda _key, _fallback: "ticked"
            app.owner = NS(on=peers[0]) if platform == "mac" else protocol.read_id(peers[0])
            app._shortcut_cycle = app._cycle_order = order
            app._ready = app._cycle_ready = lambda ident: ident != peers[1]
            app._held_back = lambda ident: ident == peers[2]
            app._announce_shortcut_skips = announcements.append
            target = app._cycle_target(mode="next")
            self.assertEqual(target, peers[3] if platform == "mac" else protocol.read_id(peers[3]))
            self.assertEqual(order_modes, ["next"])
            self.assertEqual(announcements, [[peers[1]]])
            app.owner = NS(on=peers[3]) if platform == "mac" else protocol.read_id(peers[3])
            self.assertIsNone(app._cycle_target(mode="next"))
            self.assertEqual(app.cfg.crossing["shortcut_goes_to"], "ticked")


class SenderOwnership(unittest.TestCase):
    def sender(self, mode="both", enabled=True):
        from core.mouse_shortcuts import MouseShortcuts
        cls = load_methods("win_app/sender.py", "LinkSender", ("on_button", "_mouse_shortcut"),
                           {"protocol": protocol, "ignored": ignored})
        app = cls()
        app._headless_input = lambda _message: False
        o = owner.Owner("source", lambda: 1000.0)
        o.set_input_mode(mode)
        o.link_up("far", True)
        o.go("far")
        o.accept("far", {"route": o.route, **({"inputs": mode} if mode != "both" else {})})
        app._owner, app.actions = o, []
        app.pointer_redirecting = mode != "keyboard"
        app._buttons_held, app._keys_down = set(), {}
        app._shake_detector = None
        app.mouse_shortcuts = MouseShortcuts()
        app._ignore_gate = ignored.Gate()
        app._drag_spent_edge = False
        app._setting = lambda _key, _fallback: enabled
        app._live = lambda: True
        app._send_pending_windows_key = lambda: None

        def feed(message):
            actions = o.input(message)
            app.actions.extend(actions)
            return owner.LOCAL not in actions

        def move(value, **_kwargs):
            app.actions.extend(o.go("far" if value else None))
            app.pointer_redirecting = value and mode != "keyboard"

        app._input, app.set_redirecting = feed, move
        return app

    def test_home_clears_held_remote_button_and_modifier_and_swallows_all_releases(self):
        app = self.sender()
        app._input({"type": "keydown", "data": {"key": "shift"}})
        self.assertTrue(app.on_button("left", True))
        app.actions.clear()
        self.assertTrue(app.on_button("back", True))
        messages = [a.message for a in app.actions if isinstance(a, owner.Send)]
        self.assertEqual(messages[:2], [{"type": "keyup", "data": {"key": "shift"}},
                                       {"type": "mouseup", "data": {"button": "left"}}])
        app.actions.clear()
        self.assertTrue(app.on_button("back", False))
        self.assertTrue(app.on_button("left", False))
        self.assertEqual(app.actions, [])

    def test_off_forwards_side_buttons_and_keyboard_only_keeps_them_local(self):
        for mode, enabled in (("both", False), ("keyboard", True)):
            app = self.sender(mode=mode, enabled=enabled)
            for down in (True, False):
                self.assertEqual(app.on_button("back", down), mode == "both")
            messages = [a.message for a in app.actions if isinstance(a, owner.Send)]
            self.assertEqual(messages, [{"type": "mousedown", "data": {"button": "back"}},
                                        {"type": "mouseup", "data": {"button": "back"}}] if mode == "both" else [])
            self.assertTrue(app._owner.away)


if __name__ == "__main__":
    unittest.main()
