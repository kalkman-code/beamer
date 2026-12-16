"""Execute Mac methods from AST without loading GUI frameworks."""

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

from core import feature_flags, protocol, return_edge, virtual_desktops, ways
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from mac_app import crossing

MAC = Path(__file__).resolve().parents[2] / "mac_app"
SCREEN = return_edge.Rect(0, 0, 100, 100)
PEER = protocol.id_text(bytes(range(1, 17)))


def methods(filename, owner, names, namespace=None):
    path = MAC / filename
    body = ast.parse(path.read_text(encoding="utf-8")).body
    if owner:
        body = next(node.body for node in body if isinstance(node, ast.ClassDef) and node.name == owner)
    selected = [node for node in body if isinstance(node, ast.FunctionDef) and node.name in names]
    result = dict(namespace or {})
    exec(compile(ast.Module(body=selected, type_ignores=[]), str(path), "exec"), result)
    return result


class MacDesktopIntegration(unittest.TestCase):
    def test_sender_and_receiver_recheck_live_pair_and_capability(self):
        extracted = methods("bridge.py", "KVMController",
                            {"_desktop_peer", "send_desktop_action", "receive_desktop_action"},
                            {"protocol": protocol, "feature_flags": feature_flags, "CAPABILITIES": ("desktop_actions_v1",)})
        controller = type("Controller", (), extracted)()
        peer = dict(id=PEER, platform="windows", port=24800, in_use=True,
                    send=True, allow_drive=True)
        controller.book = SimpleNamespace(peers=lambda: [peer])
        post = mock.Mock(return_value=True)
        session = object()
        link = SimpleNamespace(live=lambda: True, caps=set(), post=post,
                               desktop_action_session=lambda: session)
        controller._peers_up = {PEER: link}
        controller.responder = None
        controller.beam_endpoint = None
        controller.local_actions = SimpleNamespace(command=mock.Mock(return_value=True))
        self.assertFalse(controller.send_desktop_action(PEER, "desktop", 3))
        link.caps.add("desktop_actions_v1")
        self.assertTrue(controller.send_desktop_action(PEER, "desktop", 3))
        post.assert_called_once_with(protocol.desktop_action_msg("desktop", 3))
        self.assertTrue(controller.receive_desktop_action(PEER, protocol.desktop_action_msg("next"), source=link))
        allowed = controller.local_actions.command.call_args.kwargs["allowed"]
        self.assertTrue(allowed())
        peer["allow_drive"] = False
        self.assertFalse(allowed())
        peer["allow_drive"] = True
        self.assertTrue(allowed())
        session = object()
        self.assertFalse(allowed())
        self.assertTrue(controller.receive_desktop_action(PEER, protocol.desktop_action_msg("next"), source=link))
        allowed = controller.local_actions.command.call_args.kwargs["allowed"]
        self.assertTrue(allowed())
        controller._peers_up.clear()
        self.assertFalse(allowed())
        peer["in_use"] = False
        self.assertFalse(controller.send_desktop_action(PEER, "next"))

    def test_machine_jump_wins_over_local_desktop_hotkey(self):
        quartz = SimpleNamespace(kCGEventKeyDown=1, kCGEventKeyUp=2,
                                 kCGKeyboardEventKeycode="code", kCGKeyboardEventAutorepeat="repeat",
                                 kCGEventFlagMaskControl=1, kCGEventFlagMaskAlternate=2,
                                 kCGEventFlagMaskShift=4, kCGEventFlagMaskCommand=8,
                                 CGEventGetIntegerValueField=lambda event, field: event[field],
                                 CGEventGetFlags=lambda event: event["flags"])
        handler = methods("bridge.py", "KVMController", {"_handle_jump_key"},
                          {"ways": ways, "SPECIAL_KEY_NAMES": {}, "PRINTABLE_KEY_FALLBACKS": {0: "a"}})[
                              "_handle_jump_key"]
        peers = [dict(id=PEER, port=24800, in_use=True, jump_key="ctrl+a")]
        controller = SimpleNamespace(quartz=quartz, _jump_swallowed=set(), jump_recording=False,
                                     cfg=SimpleNamespace(crossing={}),
                                     translator=SimpleNamespace(_unicode_character=lambda *_: None),
                                     book=SimpleNamespace(peers=lambda: peers),
                                     owner=SimpleNamespace(on=None), set_redirecting=mock.Mock(),
                                     local_actions=SimpleNamespace(queue_hotkey=mock.Mock(return_value=True)))
        event = dict(code=0, repeat=0, flags=1)
        self.assertTrue(handler(controller, quartz.kCGEventKeyDown, event))
        controller.set_redirecting.assert_called_once()
        controller.local_actions.queue_hotkey.assert_not_called()
        self.assertTrue(handler(controller, quartz.kCGEventKeyUp, event))
        peers.clear()
        self.assertTrue(handler(controller, quartz.kCGEventKeyDown, event))
        controller.local_actions.queue_hotkey.assert_called_once_with("ctrl+a")

    def test_editor_candidate_and_numbered_binding_persist(self):
        extracted = methods("local_actions_ui.py", "Editor",
                            {"candidate", "record_numbered", "mark_numbered", "save_accept_remote"},
                            {"uuid": SimpleNamespace(uuid4=lambda: "new")})
        editor = type("Editor", (), extracted)()
        editor.shell_targets = {}
        choice = lambda value: SimpleNamespace(value=value)
        for name, value in dict(saved="", display="screen", action="desktop", enabled=True,
                                shape="hotkey", edge="left", corner="top_left", target="normal",
                                desktop="3", machine=PEER, continuation=PEER, push_count="4",
                                hotkey="ctrl+alt+3").items():
            setattr(editor, name, choice(value))
        editor.geometry = {name: choice(value) for name, value in dict(
            start=0, end=100, x=40, y=40, width=20, height=20).items()}
        row = editor.candidate()
        self.assertEqual((row["desktop"], row["hotkey"], row["peer"]), (3, "ctrl+alt+3", PEER))
        self.assertNotIn("push_count", row)
        self.assertNotIn("continuation", row)
        self.assertEqual(virtual_desktops.normalise({"actions": [row]})["actions"][0]["desktop"], 3)
        editor.shape.value = "edge"
        editor.action.value = "next"
        editor.machine.value = ""
        continuation = virtual_desktops.normalise({"actions": [editor.candidate()]})["actions"][0]
        self.assertEqual(continuation["continuation"], PEER)
        self.assertNotIn("push_count", continuation)
        editor.config = virtual_desktops.normalise(None)
        editor.numbered_index = choice("3")
        # The tick can be set only once a shortcut is recorded (13ad82d28), so recording one enables it.
        editor.numbered_checked = SimpleNamespace(value=True, set_enabled=mock.Mock())
        editor.accept_remote = choice(True)
        editor.commit = mock.Mock()
        editor.record_numbered("ctrl+3")
        self.assertEqual(editor.config["numbered_shortcuts"]["3"], "ctrl+3")
        self.assertFalse(editor.numbered_checked.value)
        editor.numbered_checked.set_enabled.assert_called_once_with(True)
        editor.mark_numbered(True)
        editor.save_accept_remote()
        self.assertTrue(editor.config["numbered_checked"]["3"])
        self.assertTrue(editor.config["accept_remote"])
        self.assertEqual(editor.commit.call_count, 3)

    def test_handoff_uses_selected_machine_route_geometry(self):
        handoff = methods("local_actions_mac.py", "Backend", {"handoff"},
                          {"return_edge": return_edge, "crossing": crossing})["handoff"]
        way = crossing.Ways(PEER, frozenset({"edge"}), "left", frozenset(), "top_left",
                            "0", "peer-display", "right", (.2, .6), (.4, .8))
        controller = SimpleNamespace(receiving=True, set_redirecting=mock.Mock(return_value=True),
                                     crossing=SimpleNamespace(ways=[way]), notch_range=None,
                                     _current_desktop_bounds=lambda: (0, 0, 100, 100),
                                     _current_displays=lambda: [(0, 0, 100, 100)],
                                     _crossing_ready=lambda peer: True)
        backend = SimpleNamespace(controller=controller, displays=lambda: {"screen": SCREEN},
                                  pointer=lambda: (0, 50))
        decision = SimpleNamespace(peer=PEER, action=dict(display="screen", edge="left"))
        self.assertEqual(handoff(backend, decision), "unsupported")
        controller.set_redirecting.assert_not_called()
        controller.receiving = False
        self.assertEqual(handoff(backend, decision), "accepted")
        self.assertEqual(controller.set_redirecting.call_args.kwargs["edge"], "right")
        expected = crossing.CrossingEngine._landing_offset(
            crossing.CrossingEngine._offset("left", (0, 50), (0, 0, 100, 100)), way)
        self.assertEqual(controller.set_redirecting.call_args.kwargs["offset"], expected)
        self.assertNotEqual(expected, .5)
        self.assertEqual(controller.set_redirecting.call_args.kwargs["display"], "peer-display")
        self.assertEqual(controller.set_redirecting.call_args.kwargs["side"], "right")
        controller.set_redirecting.reset_mock()
        controller.crossing.ways = []
        self.assertEqual(handoff(backend, decision), "unsupported")
        controller.set_redirecting.assert_not_called()

        controller.crossing.ways = [crossing.Ways(
            PEER, frozenset({"edge"}), "left", frozenset(), "top_left",
            "1", "peer-second", "right", (.2, .6), (.4, .8))]
        controller._current_desktop_bounds = lambda: (0, 0, 200, 150)
        controller._current_displays = lambda: [(0, 0, 100, 100), (100, 50, 200, 150)]
        backend.displays = lambda: {"screen": SCREEN, "second": return_edge.Rect(100, 50, 100, 100)}
        backend.pointer = lambda: (100, 100)
        decision.action["display"] = "second"
        self.assertEqual(handoff(backend, decision), "accepted")
        selected_way = controller.crossing.ways[0]
        local_offset = crossing.CrossingEngine._landing_offset(
            crossing.CrossingEngine._offset("left", (100, 100), (100, 50, 200, 150)), selected_way)
        self.assertEqual(controller.set_redirecting.call_args.kwargs["offset"], local_offset)
        self.assertEqual(controller.set_redirecting.call_args.kwargs["display"], "peer-second")

        notch_way = crossing.Ways(PEER, frozenset({"notch"}), "top", frozenset(), "top_left",
                                  "1", "peer-notch", "bottom", (.4, .6), (.1, .3))
        wrong_display = crossing.Ways(PEER, frozenset({"notch"}), "top", frozenset(), "top_left",
                                      "0", "wrong-peer-display", "bottom", (.4, .6), (.1, .3))
        controller.crossing.ways = [wrong_display, notch_way]
        controller._current_desktop_bounds = lambda: (0, 0, 200, 100)
        controller._current_displays = lambda: [(100, 0, 200, 100), (0, 0, 100, 100)]
        controller.notch_range = (40, 60)
        backend.displays = lambda: {"screen": SCREEN}
        backend.pointer = lambda: (50, 0)
        decision.action.update(display="screen", edge="top")
        self.assertEqual(handoff(backend, decision), "accepted")
        notch_offset = crossing.CrossingEngine._landing_offset(
            crossing.CrossingEngine._offset("top", (50, 0), (0, 0, 100, 100)), notch_way)
        self.assertEqual(controller.set_redirecting.call_args.kwargs["offset"], notch_offset)
        self.assertEqual(controller.set_redirecting.call_args.kwargs["display"], "peer-notch")
        self.assertEqual(controller.set_redirecting.call_args.kwargs["side"], "bottom")


if __name__ == "__main__":
    unittest.main()
