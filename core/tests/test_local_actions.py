"""Exercise the common runtime with synthetic desktops and the real gesture engine."""

import unittest

from core import desk_zones, local_actions, return_edge, shell_targets
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401


class Backend:
    def __init__(self):
        self.point = (0, 50)
        self.flags = dict(effects=False, resistance_px=0, topology=1)
        self.placements, self.switches, self.feedbacks, self.saved = [], [], [], []
        self.status = "accepted"

    def displays(self):
        return {"screen": return_edge.Rect(0, 0, 100, 100)}

    def pointer(self):
        return self.point

    def state(self):
        return dict(self.flags)

    def place(self, position):
        self.point = position
        self.placements.append(position)

    def switch(self, decision):
        self.switches.append(decision)
        return self.status

    def feedback(self, decision):
        self.feedbacks.append(decision)

    def save(self, config):
        self.saved.append(config)


def config(action="wrap", **row):
    return dict(actions=[dict(id="action", display="screen", shape="edge", edge="left",
                              action=action, enabled=True, **row)])


class Runtime(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.backend = Backend()

    def runtime(self, action="wrap", **row):
        return local_actions.Runtime(self.backend, config(action, **row), clock=lambda: self.now)

    def test_wrap_reuses_local_placement_and_blocks_every_arrival_edge(self):
        runtime = self.runtime()
        self.assertEqual(runtime.motion(-20, 0), (True, True))
        self.assertEqual(self.backend.placements, [(95, 50)])
        self.assertEqual(runtime.motion(20, 0), (False, True))
        self.assertEqual(self.backend.switches, [])

    def test_ssh_dispatch_injects_launcher_and_debounces_each_action_id(self):
        calls = []
        runtime = local_actions.Runtime(self.backend, clock=lambda: self.now, platform="linux",
                                        ssh_launcher=lambda argv, flags: calls.append((argv, flags)) or "accepted",
                                        ssh_which=lambda name: name == "konsole")
        row = {"id": "corner-ssh", "action": "ssh", "ssh": {"host": "lab.example", "user": "sam", "port": 2222}}
        from core.virtual_desktops import Decision
        runtime._dispatch(Decision("switch", row, request_id=1))
        runtime._dispatch(Decision("switch", row, request_id=2))
        self.assertEqual(calls, [(["konsole", "-e", "ssh", "-p", "2222", "sam@lab.example"], 0)])
        self.now = 10
        runtime._dispatch(Decision("switch", row, request_id=3))
        self.assertEqual(len(calls), 2)

    def test_ssh_availability_reports_invalid_target_or_missing_terminal(self):
        self.assertEqual(local_actions.ssh_unavailable_reason({"alias": "-bad"}, platform="mac"),
                         "invalid_target")
        self.assertEqual(local_actions.ssh_unavailable_reason({"alias": "lab"}, platform="linux",
                                                                which=lambda _name: False), "no_terminal")

    def test_flatpak_without_open_uri_copies_the_command_and_reports_it(self):
        notices = []
        runtime = local_actions.Runtime(self.backend, clock=lambda: self.now, platform="linux",
                                        ssh_launcher=lambda *_args: self.fail("unexpected launcher"),
                                        ssh_flatpak=True, ssh_which=lambda _name: False,
                                        ssh_notice=lambda *notice: notices.append(notice))
        from core.virtual_desktops import Decision
        runtime._dispatch(Decision("switch", {"id": "corner-ssh", "action": "ssh",
                                               "ssh": {"host": "lab.example", "user": "sam", "port": 22}},
                                   request_id=1))
        self.assertEqual(notices, [("copied", "ssh -p 22 sam@lab.example")])

    def test_flatpak_with_an_opener_still_copies_the_command(self):
        notices, launched = [], []
        runtime = local_actions.Runtime(self.backend, clock=lambda: self.now, platform="linux",
                                        ssh_launcher=lambda argv, flags: launched.append(argv) or "accepted",
                                        ssh_flatpak=True, ssh_which=lambda name: name == "xdg-open",
                                        ssh_notice=lambda *notice: notices.append(notice))
        from core.virtual_desktops import Decision
        runtime._dispatch(Decision("switch", {"id": "corner-ssh", "action": "ssh",
                                               "ssh": {"host": "lab.example", "user": "sam", "port": 22}},
                                   request_id=1))
        self.assertEqual(launched, [["xdg-open", "ssh://sam@lab.example:22"]])
        self.assertEqual(notices, [("copied", "ssh -p 22 sam@lab.example")])

    def test_queued_switch_deadline_never_calls_peer(self):
        runtime = self.runtime("next", continuation="peer")
        self.backend.status = "queued"
        self.assertEqual(runtime.motion(-20, 0), (True, True))
        self.assertEqual(len(self.backend.switches), 1)
        request = self.backend.switches[0].request_id
        self.assertTrue(runtime.request_active(request))
        self.now = 2.1
        runtime.tick()
        self.assertFalse(runtime.request_active(request))
        self.assertEqual(self.backend.feedbacks[-1].kind, "failed_unknown")
        self.assertEqual(len(self.backend.switches), 1)

    def test_remote_held_key_prevents_local_chord(self):
        runtime = self.runtime("next")
        self.assertEqual(runtime.motion(-20, 0, {("key", "ctrl"): None}), (False, False))
        self.assertEqual(self.backend.switches, [])

    def test_cancelled_queued_switch_cannot_complete(self):
        runtime = self.runtime("next")
        runtime.motion(-20, 0)
        request = self.backend.switches[0].request_id
        runtime.cancel()
        self.assertFalse(runtime.request_active(request))
        runtime.complete(request, "observed")
        self.assertNotEqual(self.backend.feedbacks[-1].kind, "observed")

    def test_cue_is_nonblocking_and_pause_cancels_placement(self):
        self.backend.flags["effects"] = True
        runtime = self.runtime()
        runtime.motion(-20, 0)
        self.assertEqual(self.backend.placements, [(0, 50)])
        self.backend.flags["paused"] = True
        self.now = .1
        runtime.tick()
        self.assertNotIn((95, 50), self.backend.placements)

    def test_rectangle_dwell_does_not_freeze_pointer(self):
        runtime = local_actions.Runtime(self.backend, dict(actions=[dict(
            id="escape", display="screen", shape="rectangle", rect=[0, 0, .5, 1],
            action="escape", target="previous", enabled=True)]), clock=lambda: self.now)
        self.backend.flags["fullscreen"] = "confirmed"
        self.assertEqual(runtime.motion(1, 0), (False, False))
        self.assertEqual(self.backend.placements, [])
        self.now = .51
        runtime.tick()
        self.assertEqual(len(self.backend.switches), 1)

    def test_default_off_does_not_read_desktop_or_permissions(self):
        self.backend.state = lambda: self.fail("default-off queried desktop")
        runtime = local_actions.Runtime(self.backend)
        self.assertEqual(runtime.motion(-100, 0), (False, False))
        self.assertEqual(runtime.tick(), (False, False))

    def test_conflict_latches_are_saved_once_and_never_become_machine_routes(self):
        self.backend.flags["machine_zones"] = [dict(display="screen", edge="left", shape="edge")]
        runtime = self.runtime()
        runtime.motion(-20, 0)
        runtime.tick()
        self.assertEqual(len(self.backend.saved), 1)
        self.assertEqual(self.backend.saved[0]["actions"][0]["conflict"], "machine")
        self.assertEqual(self.backend.placements, [])


class LocalChord(unittest.TestCase):
    def test_owned_keys_release_in_reverse_order(self):
        calls = []
        local_actions.inject_chord(lambda key, down: calls.append((key, down)), "ctrl+cmd+left")
        self.assertEqual(calls, [("ctrl", True), ("cmd", True), ("left", True),
                                 ("left", False), ("cmd", False), ("ctrl", False)])

    def test_partial_failure_releases_attempted_key_and_prior_modifiers(self):
        calls = []
        def inject(key, down):
            calls.append((key, down))
            if key == "left" and down:
                raise RuntimeError("insertion failed")
        with self.assertRaises(RuntimeError):
            local_actions.inject_chord(inject, "ctrl+left")
        self.assertEqual(calls, [("ctrl", True), ("left", True), ("left", False), ("ctrl", False)])

    def test_invalid_chord_never_injects(self):
        calls = []
        with self.assertRaises(ValueError):
            local_actions.inject_chord(lambda *args: calls.append(args), "ctrl+arbitrary")
        self.assertEqual(calls, [])


class ShellCrossing(unittest.TestCase):
    def target(self, platform="mac"):
        return dict(platform=platform, app="terminal", pid=42, started="123",
                    window="7", session="synthetic-session", title="Work shell")

    def runtime(self, target, *, platform="mac", backend=None):
        backend = backend or Backend()
        document = desk_zones.paint(desk_zones.empty(), "computer", "screen", [
            {"side": "left", "span": [0.2, 0.8]}],
            {"kind": "shell", "shell": target}, zone_id="terminal")
        return local_actions.Runtime(backend, desk_zones.compile_runtime(document, "computer"),
                                     platform=platform), backend

    def test_painted_shell_dispatches_symbolic_identity_on_each_supported_platform(self):
        for platform, native in (("mac", "mac"), ("macos", "mac"), ("windows", "windows"),
                                 ("win", "windows"), ("linux", "x11"), ("linux_x11", "x11")):
            with self.subTest(platform=platform):
                target = self.target(native)
                runtime, backend = self.runtime(target, platform=platform)
                backend.flags["supported"] = ("shell",)
                backend.status = "observed"
                self.assertEqual(runtime.motion(-20, 0), (True, True))
                self.assertEqual(len(backend.switches), 1)
                self.assertEqual(backend.switches[0].action["shell"], target)
                self.assertIsNone(backend.switches[0].chord)
                self.assertEqual(backend.placements, [])
                self.assertEqual(runtime.last_decision.kind, "observed")

    def test_wrong_platform_is_rejected_even_if_backend_advertises_shell(self):
        runtime, backend = self.runtime(self.target("windows"))
        backend.flags["supported"] = ("shell",)
        runtime.motion(-20, 0)
        self.assertEqual(backend.switches, [])
        self.assertEqual(runtime.last_decision.kind, "unsupported")

    def test_wayland_never_dispatches_even_if_backend_advertises_shell(self):
        runtime, backend = self.runtime(self.target("x11"), platform="wayland")
        backend.flags["supported"] = ("shell",)
        runtime.motion(-20, 0)
        self.assertEqual(backend.switches, [])
        self.assertEqual(runtime.last_decision.kind, "unsupported")

    def test_remote_command_contract_does_not_accept_shell_actions(self):
        runtime = local_actions.Runtime(Backend(), {"accept_remote": True})
        self.assertFalse(runtime.command("shell"))

    def test_shell_corner_dispatches_once_and_guards_repeat_without_warping(self):
        target = self.target()
        row = dict(id="terminal", display="screen", action="shell", enabled=True,
                   shape="corner", corner="top_left", edge="left", shell=target)
        document = desk_zones.migrate("computer", [], {"actions": [row]})
        backend = Backend()
        backend.point = (0, 0)
        backend.flags["supported"] = ("shell",)
        backend.status = "observed"
        runtime = local_actions.Runtime(backend, desk_zones.compile_runtime(document, "computer"))
        self.assertEqual(runtime.motion(-20, -20), (True, True))
        self.assertEqual(runtime.last_decision.kind, "observed")
        self.assertEqual(backend.switches[0].action["shell"], target)
        self.assertIsNone(backend.switches[0].chord)
        self.assertEqual(runtime.motion(-20, -20), (False, True))
        self.assertEqual(len(backend.switches), 1)
        self.assertEqual(backend.placements, [])

    def test_shell_availability_explains_platform_and_missing_window(self):
        target = self.target()
        reason = local_actions.shell_unavailable_reason
        self.assertEqual(reason(target, platform="wayland", windows=[]), "wayland")
        self.assertEqual(reason(target, platform="linux_wayland", windows=[]), "wayland")
        self.assertEqual(reason(target, platform="other", windows=[]), "unsupported_platform")
        self.assertEqual(reason(target, platform="windows", windows=[]), "different_platform")
        self.assertEqual(reason({**target, "command": "pwd"}, platform="mac", windows=[]), "invalid_target")
        self.assertEqual(reason(target, platform="mac", windows=[]), "window_unavailable")
        self.assertEqual(reason(target, platform="mac", windows=[target, target]), "window_unavailable")
        self.assertIsNone(reason(target, platform="mac", windows=[{**target, "title": "Renamed"}]))
        for key, value in (("pid", 43), ("started", "124"), ("window", "8"), ("session", "old")):
            with self.subTest(key=key):
                self.assertEqual(reason(target, platform="mac", windows=[{**target, key: value}]),
                                 "window_unavailable")

    def test_paused_locked_unpermitted_and_held_input_never_dispatch_shell(self):
        for flags in (dict(paused=True), dict(locked=True), dict(permission=False),
                      dict(buttons=True), dict(modifiers=True), dict(supported=())):
            with self.subTest(flags=flags):
                runtime, backend = self.runtime(self.target())
                backend.flags.update(supported=("shell",))
                backend.flags.update(flags)
                runtime.motion(-20, 0)
                self.assertEqual(backend.switches, [])
                self.assertEqual(backend.placements, [])

    def test_stale_identity_never_reaches_synthetic_activation(self):
        target = self.target()
        runtime, backend = self.runtime(target)
        backend.flags["supported"] = ("shell",)
        activations = []
        backend.switch = lambda decision: shell_targets.activate(
            decision.action["shell"], [{**target, "started": "replacement"}],
            lambda row: activations.append(row) or True, lambda row: True)
        runtime.motion(-20, 0)
        self.assertEqual(activations, [])
        self.assertEqual(runtime.last_decision.kind, "failed_unknown")


if __name__ == "__main__":
    unittest.main()
