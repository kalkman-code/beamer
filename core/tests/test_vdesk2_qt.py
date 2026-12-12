"""Source-level and adapter checks for numbered desktop requests on Qt platforms."""

import ast
import pathlib
import sys
import unittest
import uuid
from types import SimpleNamespace
from unittest import mock

# The Qt app imports its sibling modules by bare name, as it does when run from win_app.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "win_app"))

from core import protocol, virtual_desktops
from core.return_edge import Rect
from win_app import desktop_x11, sender, virtual_desktop_actions


ROOT = pathlib.Path(__file__).resolve().parents[2]


class NumberedSettingsTests(unittest.TestCase):
    def test_numbered_shortcuts_are_opt_in_and_normalised(self):
        config = virtual_desktops.normalise({
            "numbered_shortcuts": {"1": "ctrl+cmd+1", "16": "ctrl+cmd+f16", "17": "ctrl+cmd+f17"},
            "numbered_checked": {"1": True, "16": 1},
            "accept_remote": True,
        }, platform="windows")
        self.assertEqual(config["numbered_shortcuts"]["1"], "ctrl+cmd+1")
        self.assertNotIn("17", config["numbered_shortcuts"])
        self.assertTrue(config["numbered_checked"]["1"])
        self.assertFalse(config["numbered_checked"]["16"])
        self.assertTrue(config["accept_remote"])
        self.assertFalse(virtual_desktops.normalise(None, platform="windows")["accept_remote"])


class BackendTests(unittest.TestCase):
    def _backend(self, *, wayland=False):
        sender = SimpleNamespace(driven=lambda: False, go=mock.Mock(return_value=True),
                                 _entries=[], _zone_list=[], crossing_paused=False, crossing_held=False,
                                 redirecting=False, _buttons_held=set(), _keys_down=set())
        app = SimpleNamespace(sender=sender, _config=None, server=SimpleNamespace(available=lambda: True),
                              send_desktop_action=mock.Mock(return_value=True))
        desktop = SimpleNamespace(switch_workspace=mock.Mock(return_value=("accepted", (2, 4))),
                                  cursor_position=lambda: (0, 0), refresh_lock_state=lambda: False,
                                  display_map=lambda: {})
        parts = SimpleNamespace(WAYLAND=wayland, desktop=desktop,
                                injector=SimpleNamespace(inject_key=mock.Mock()))
        backend = virtual_desktop_actions.Backend(app, parts)
        backend.runtime = SimpleNamespace(config={"setup_checked": {},
                                                  "numbered_checked": {"3": True},
                                                  "numbered_shortcuts": {"3": "ctrl+cmd+3"}})
        backend._input_ready = lambda **_kwargs: True
        return backend, app, desktop

    def test_numbered_x11_uses_stateful_workspace_activation(self):
        backend, _app, desktop = self._backend()
        backend.parts.WAYLAND = False
        backend.parts.desktop = desktop
        decision = SimpleNamespace(action={"action": "desktop", "desktop": 3},
                                   request_id=7, chord=None)
        self.assertEqual(backend.switch(decision), "accepted")
        desktop.switch_workspace.assert_called_once_with(3, escape=False)
        self.assertEqual(backend.pending, (7, (2, 4)))

    def test_remote_request_is_gated_on_wayland(self):
        backend, app, _desktop = self._backend(wayland=True)
        decision = SimpleNamespace(peer=protocol.id_text(bytes.fromhex("a" * 32)),
                                   action={"action": "desktop", "desktop": 3})
        self.assertEqual(backend.remote(decision), "failed_unknown")
        app.send_desktop_action.assert_not_called()

    def test_remote_request_passes_symbolic_action_only(self):
        backend, app, _desktop = self._backend()
        peer = protocol.id_text(bytes.fromhex("a" * 32))
        decision = SimpleNamespace(peer=peer, action={"action": "desktop", "desktop": 3})
        self.assertEqual(backend.remote(decision), "accepted")
        app.send_desktop_action.assert_called_once_with(peer, "desktop", 3)

    def test_remote_hotkey_can_dispatch_while_redirecting(self):
        backend, app, _desktop = self._backend()
        app.sender.redirecting = True
        self.assertTrue(virtual_desktop_actions.Backend._input_ready(
            backend, allow_redirecting=True))
        self.assertFalse(virtual_desktop_actions.Backend._input_ready(backend))
        backend._input_ready = lambda **kwargs: virtual_desktop_actions.Backend._input_ready(
            backend, **kwargs)
        peer = protocol.id_text(bytes.fromhex("a" * 32))
        decision = SimpleNamespace(peer=peer, action={"action": "next", "shape": "hotkey"})
        self.assertEqual(backend.remote(decision), "accepted")
        app.send_desktop_action.assert_called_once_with(peer, "next", None)

    def test_counted_handoff_keeps_matching_contact_landing_geometry(self):
        backend, app, desktop = self._backend()
        peer = protocol.id_text(bytes.fromhex("a" * 32))
        rect = Rect(0, 0, 100, 100)
        desktop.local_display_map = lambda: {"stable-source": rect}
        desktop.display_map = lambda: {"2": rect}
        desktop.cursor_position = lambda: (96, 25)
        app.sender._entries = [{"id": peer, "name": "Peer", "in_use": True}]
        app.sender._zone_list = [{"kind": "edge", "peer": peer, "display": "2", "side": "right",
                                  "contact_span": [.2, .8], "target_span": [.1, .9],
                                  "target_display": "remote-display-3", "target_side": "left"}]
        decision = SimpleNamespace(peer=peer, action={"display": "stable-source", "action": "next",
                                                     "shape": "edge", "edge": "right", "span": [.2, .8]})
        self.assertEqual(backend.handoff(decision), "accepted")
        args, kwargs = app.sender.go.call_args
        self.assertEqual(args[:2], (protocol.read_id(peer), "left"))
        self.assertAlmostEqual(args[2], 1 / 6)
        self.assertEqual(kwargs, {"display": "remote-display-3", "side": "left"})
        self.assertNotIn("stable-source", args)

    def test_counted_handoff_refuses_to_take_input_while_driven(self):
        backend, app, _desktop = self._backend()
        app.sender.driven = lambda: True
        decision = SimpleNamespace(peer=protocol.id_text(bytes.fromhex("a" * 32)),
                                   action={"display": "stable-source", "edge": "right"})
        self.assertEqual(backend.handoff(decision), "unsupported")
        app.sender.go.assert_not_called()

    def test_windows_number_uses_checked_recorded_chord(self):
        backend, _app, desktop = self._backend()
        delattr(desktop, "switch_workspace")
        decision = SimpleNamespace(action={"action": "desktop", "desktop": 3}, request_id=8,
                                   chord=None)
        self.assertEqual(backend.switch(decision), "accepted")
        inject = backend.parts.injector.inject_key
        self.assertEqual(inject.call_args_list,
                         [mock.call("ctrl", True), mock.call("cmd", True), mock.call("3", True),
                          mock.call("3", False), mock.call("cmd", False), mock.call("ctrl", False)])

    def test_source_keeps_jump_priority_before_local_hotkey(self):
        source = ast.parse((ROOT / "win_app" / "sender.py").read_text(encoding="utf-8"))
        method = next(node for cls in source.body if isinstance(cls, ast.ClassDef)
                      for node in cls.body if isinstance(node, ast.FunctionDef)
                      and node.name == "handle_jump_key")
        text = ast.unparse(method)
        self.assertLess(text.index("ways.jump_peer"), text.index("queue_hotkey"))

    def test_wayland_does_not_swallow_local_desktop_hotkey(self):
        queue = mock.Mock(return_value=True)
        fake = SimpleNamespace(_jump_modifiers={"cmd"}, _jump_pressed=set(),
                               _jump_swallowed=set(), jump_recording=False, _entries=[],
                               _config=SimpleNamespace(home_chord="ctrl+alt+shift+h"),
                               local_actions=SimpleNamespace(queue_hotkey=queue,
                                   backend=SimpleNamespace(parts=SimpleNamespace(WAYLAND=True))))
        self.assertFalse(sender.LinkSender.handle_jump_key(fake, "1", True))
        queue.assert_not_called()


class X11NumberedTests(unittest.TestCase):
    def test_numbered_target_is_one_based_and_bounded(self):
        conn = SimpleNamespace()
        with mock.patch.object(desktop_x11, "_session") as session, \
             mock.patch.object(desktop_x11, "_workspace_state", return_value=(1, 4)), \
             mock.patch.dict("sys.modules", {"Xlib": mock.MagicMock(),
                                             "Xlib.protocol": mock.MagicMock(),
                                             "Xlib.protocol.event": mock.MagicMock()}):
            session.return_value.__enter__.return_value = conn
            self.assertEqual(desktop_x11.switch_workspace(0), ("unsupported", None))
            self.assertEqual(desktop_x11.switch_workspace(5), ("boundary", None))


class QtSourcePersistenceTests(unittest.TestCase):
    def test_save_assignment_preserves_corner_hotkey_and_remote_rules(self):
        source = ast.parse((ROOT / "win_app" / "virtual_desktop_controls.py").read_text(encoding="utf-8"))
        method = next(node for cls in source.body if isinstance(cls, ast.ClassDef)
                      and cls.name == "LocalActionsModule" for node in cls.body
                      if isinstance(node, ast.FunctionDef) and node.name == "save_assignment")
        namespace = {"uuid": uuid, "virtual_desktops": virtual_desktops, "tr": lambda value: value}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])),
                     "virtual_desktop_controls.py", "exec"), namespace)
        peer = protocol.id_text(bytes.fromhex("a" * 32))

        def control(value):
            return SimpleNamespace(currentData=lambda: value, value=lambda: value,
                                   isChecked=lambda: value)

        def saved(action, shape, destination, hotkey="", continuation=""):
            fake = SimpleNamespace(
                selection=control(""), action=control(action), shape=control(shape),
                display=control("stable-source"), edge=control("right"), enabled=control(True),
                start=control(20), end=control(80), desktop=control(4),
                hotkey=SimpleNamespace(value=hotkey), corner=control("top_right"),
                destination=control(destination), continuation=control(continuation),
                push_count=control(3), target=control("normal"),
                rect_fields=[control(0), control(0), control(20), control(20)],
                config={"actions": []}, platform="windows", status=SimpleNamespace(setText=mock.Mock()),
                app=SimpleNamespace(local_action_backend=SimpleNamespace(
                    displays=lambda: {"stable-source": Rect(0, 0, 100, 100)}, machine_zones=lambda _d: [])),
                refresh_assignments=mock.Mock())
            def persist():
                fake.config = virtual_desktops.normalise(fake.config, platform="windows")
            fake.persist = persist
            namespace["save_assignment"](fake)
            self.assertEqual(len(fake.config["actions"]), 1)
            return fake.config["actions"][0]

        corner = saved("desktop", "corner", peer)
        self.assertEqual((corner["corner"], corner["desktop"], corner["peer"]),
                         ("top_right", 4, peer))
        hotkey = saved("next", "hotkey", peer, hotkey="ctrl+alt+f8")
        self.assertEqual((hotkey["hotkey"], hotkey["peer"]), ("ctrl+alt+f8", peer))
        remote_edge = saved("next", "edge", peer, continuation=peer)
        self.assertNotIn("push_count", remote_edge)
        self.assertNotIn("continuation", remote_edge)
        local_edge = saved("next", "edge", "", continuation=peer)
        self.assertEqual(local_edge["continuation"], peer)
        self.assertNotIn("push_count", local_edge)


if __name__ == "__main__":
    unittest.main()
