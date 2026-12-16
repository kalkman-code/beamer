"""Desktop assignments, direct commands and verified terminal continuation."""

import unittest

from core import local_actions, return_edge, virtual_desktops as vd
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401


PEER = "AQEBAQEBAQEBAQEBAQEBAQ"


def row(action="desktop", shape="edge", **extra):
    return dict(id="assignment", display="screen", action=action, shape=shape,
                edge="left", enabled=True, **extra)


class Backend:
    def __init__(self):
        self.point = (0, 50)
        self.flags = dict(effects=False, resistance_px=0, topology=1)
        self.decisions = []
        self.status = "accepted"
        self.session = object()

    def remote_session(self, peer):
        return self.session

    def displays(self):
        return {"screen": return_edge.Rect(0, 0, 100, 100)}

    def pointer(self):
        return self.point

    def state(self):
        return dict(self.flags)

    def place(self, position):
        self.point = position

    def switch(self, decision):
        self.decisions.append(("switch", decision))
        return self.status

    def remote(self, decision):
        self.decisions.append(("remote", decision))
        return self.status

    def handoff(self, decision):
        self.decisions.append(("handoff", decision))
        return self.status

    def feedback(self, decision):
        pass

    def save(self, config):
        pass


class Persistence(unittest.TestCase):
    def test_desktop_assignment_and_remote_peer_survive_validation(self):
        config = vd.normalise({"actions": [row(desktop=4, peer=PEER)]})
        self.assertEqual(config["actions"][0]["desktop"], 4)
        self.assertEqual(config["actions"][0]["peer"], PEER)
        self.assertFalse(config["accept_remote"])

    def test_bad_assignments_and_malformed_remote_row_are_dropped(self):
        rows = [row(desktop=0), dict(row(desktop=True), id="bool"),
                dict(row(desktop=17), id="high"), dict(row(desktop=2, peer="peer"), id="peer")]
        config = vd.normalise({"actions": rows})
        self.assertEqual(config["actions"], [])

    def test_remote_row_cannot_also_count_local_switches(self):
        config = vd.normalise({"actions": [row("next", peer=PEER, continuation=PEER,
                                                push_count=2)]})
        self.assertEqual(config["actions"], [])

    def test_hotkey_has_no_geometry_and_numbered_settings_are_local(self):
        config = vd.normalise({"actions": [row(shape="hotkey", desktop=3, hotkey="ctrl+3")],
                               "numbered_shortcuts": {"1": "ctrl+1", "17": "ctrl+7"},
                               "numbered_checked": {"1": True}, "accept_remote": True})
        self.assertEqual(config["actions"][0]["hotkey"], "ctrl+3")
        self.assertNotIn("edge", config["actions"][0])
        self.assertEqual(config["numbered_shortcuts"], {"1": "ctrl+1"})
        self.assertEqual(config["numbered_checked"], {"1": True})
        self.assertTrue(config["accept_remote"])


class AssignmentRuntime(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.backend = Backend()

    def runtime(self, config):
        return local_actions.Runtime(self.backend, config, clock=lambda: self.now)

    def test_numbered_mac_requires_checked_binding(self):
        runtime = self.runtime({"actions": [row(desktop=2)],
                                "numbered_shortcuts": {"2": "ctrl+2"}})
        self.assertEqual(runtime.motion(-20, 0), (False, True))
        self.assertEqual(runtime.last_decision.kind, "unsupported")
        runtime.replace({"actions": [row(desktop=2)],
                         "numbered_shortcuts": {"2": "ctrl+2"},
                         "numbered_checked": {"2": True}})
        self.backend.point = (12, 50)
        runtime.motion(12, 0)
        self.backend.point = (0, 50)
        self.assertEqual(runtime.motion(-20, 0), (True, True))
        self.assertEqual(self.backend.decisions[-1][1].chord, "ctrl+2")

    def test_remote_row_uses_remote_dispatch(self):
        runtime = self.runtime({"actions": [row(desktop=2, peer=PEER)]})
        self.assertEqual(runtime.motion(-20, 0), (True, True))
        self.assertEqual(self.backend.decisions[-1][0], "remote")
        self.assertEqual(self.backend.decisions[-1][1].peer, PEER)

    def test_peer_hotkey_works_during_active_remote_control(self):
        runtime = self.runtime({"actions": [row("next", shape="hotkey", hotkey="ctrl+alt+n",
                                                peer=PEER)]})
        self.backend.flags.update(paused=True, remote_hotkey_allowed=True)
        self.assertTrue(runtime.queue_hotkey("ctrl+alt+n"))
        runtime.tick()
        self.assertEqual(self.backend.decisions[-1][0], "remote")

    def test_disconnected_or_reconnected_peer_never_gets_a_waiting_shortcut(self):
        runtime = self.runtime({"actions": [row("next", shape="hotkey", hotkey="ctrl+alt+n",
                                                peer=PEER)]})
        self.backend.session = None
        self.assertFalse(runtime.queue_hotkey("ctrl+alt+n"))
        self.backend.session = object()
        self.assertTrue(runtime.queue_hotkey("ctrl+alt+n"))
        self.backend.flags["modifiers"] = True
        runtime.tick()
        self.backend.session = object()
        self.backend.flags["modifiers"] = False
        runtime.tick()
        self.assertEqual(self.backend.decisions, [])

    def test_locked_command_is_dropped_before_unlock(self):
        runtime = self.runtime({"accept_remote": True})
        self.backend.flags["locked"] = True
        self.assertTrue(runtime.command("next"))
        runtime.tick()
        self.backend.flags["locked"] = False
        runtime.tick()
        self.assertEqual(self.backend.decisions, [])

    def test_lost_session_invalidates_an_asynchronous_native_post(self):
        runtime = self.runtime({"accept_remote": True})
        self.backend.status = "queued"
        self.assertTrue(runtime.command("next", allowed=lambda: self.backend.session is not None))
        runtime.tick()
        request = self.backend.decisions[0][1].request_id
        self.assertTrue(runtime.request_active(request))
        self.backend.session = None
        self.assertFalse(runtime.request_active(request))
        self.backend.session = object()
        self.assertFalse(runtime.request_active(request))

    def test_hotkey_waits_for_safe_tick_and_does_not_repeat(self):
        runtime = self.runtime({"actions": [row("next", shape="hotkey", hotkey="ctrl+alt+n")]})
        self.backend.flags["modifiers"] = True
        self.assertTrue(runtime.queue_hotkey("ctrl+alt+n"))
        runtime.tick()
        self.assertEqual(self.backend.decisions, [])
        self.backend.flags["modifiers"] = False
        runtime.tick()
        self.assertEqual(len(self.backend.decisions), 1)
        self.assertNotEqual(runtime.last_decision.kind, "failed_unknown")

    def test_queued_hotkey_request_survives_tick_until_adapter_posts(self):
        runtime = self.runtime({"actions": [row("next", shape="hotkey", hotkey="ctrl+alt+n")]})
        self.backend.status = "queued"
        self.assertTrue(runtime.queue_hotkey("ctrl+alt+n"))
        runtime.tick()
        self.assertEqual(len(self.backend.decisions), 1)
        request = self.backend.decisions[0][1].request_id
        self.assertTrue(runtime.request_active(request))
        self.assertIsNone(self.backend.decisions[0][1].position)
        runtime.tick()
        self.assertEqual(len(self.backend.decisions), 1)

    def test_remote_command_requires_consent_and_valid_target(self):
        runtime = self.runtime({"actions": []})
        self.assertFalse(runtime.command("desktop", 2))
        runtime.replace({"actions": [], "accept_remote": True,
                         "numbered_shortcuts": {"2": "ctrl+2"},
                         "numbered_checked": {"2": True}})
        self.assertFalse(runtime.command("wrap"))
        self.assertFalse(runtime.command("desktop", 17))
        self.assertFalse(runtime.command("next", "bad"))
        self.assertFalse(runtime.command("previous", 0))
        self.assertTrue(runtime.command("desktop", 2))
        runtime.tick()
        self.assertEqual(self.backend.decisions[-1][1].chord, "ctrl+2")

    def test_remote_command_revocation_drops_queued_request(self):
        runtime = self.runtime({"actions": [], "accept_remote": True})
        allowed = [True]
        self.assertTrue(runtime.enabled)
        self.assertTrue(runtime.command("next", allowed=lambda: allowed[0]))
        allowed[0] = False
        runtime.tick()
        self.assertEqual(self.backend.decisions, [])

    def test_legacy_request_count_cannot_authorise_handoff(self):
        runtime = self.runtime({"actions": [row("next", continuation=PEER, push_count=2)]})
        for expected in (1, 2):
            runtime.motion(-20, 0)
            self.assertEqual(len(self.backend.decisions), expected)
            self.assertEqual(self.backend.decisions[-1][0], "switch")
            self.backend.point = (12, 50)
            runtime.motion(12, 0)
            self.backend.point = (0, 50)
        runtime.motion(-20, 0)
        self.assertEqual(self.backend.decisions[-1][0], "switch")

    def test_failed_switch_cannot_authorise_machine_handoff(self):
        runtime = self.runtime({"actions": [row("next", continuation=PEER, push_count=1)]})
        self.backend.status = "failed_unknown"
        runtime.motion(-20, 0)
        self.backend.point = (12, 50)
        runtime.motion(12, 0)
        self.backend.point = (0, 50)
        self.backend.status = "accepted"
        runtime.motion(-20, 0)
        self.assertEqual(self.backend.decisions[-1][0], "switch")

    def test_timeout_does_not_invent_a_boundary(self):
        runtime = self.runtime({"actions": [row("next", continuation=PEER, push_count=2)]})
        runtime.motion(-20, 0)
        self.backend.point = (12, 50)
        runtime.motion(12, 0)
        self.backend.point = (0, 50)
        self.backend.status = "queued"
        runtime.motion(-20, 0)
        self.now = 2.1
        runtime.tick()
        self.backend.point = (12, 50)
        runtime.motion(12, 0)
        self.backend.point = (0, 50)
        self.backend.status = "accepted"
        runtime.motion(-20, 0)
        self.assertEqual(self.backend.decisions[-1][0], "switch")
        self.backend.point = (12, 50)
        runtime.motion(12, 0)
        self.backend.point = (0, 50)
        runtime.motion(-20, 0)
        self.assertEqual(self.backend.decisions[-1][0], "switch")

    def test_unsupported_switch_does_not_invent_a_boundary(self):
        runtime = self.runtime({"actions": [row("next", continuation=PEER, push_count=2)]})
        runtime.motion(-20, 0)
        self.backend.point = (12, 50)
        runtime.motion(12, 0)
        self.backend.point = (0, 50)
        self.backend.flags["supported"] = ()
        runtime.invalidate()
        runtime.motion(-20, 0)
        self.assertEqual(runtime.last_decision.kind, "unsupported")
        self.backend.point = (12, 50)
        runtime.motion(12, 0)
        self.backend.point = (0, 50)
        self.backend.flags["supported"] = ("switch",)
        runtime.invalidate()
        runtime.motion(-20, 0)
        self.backend.point = (12, 50)
        runtime.motion(12, 0)
        self.backend.point = (0, 50)
        runtime.motion(-20, 0)
        self.assertEqual(self.backend.decisions[-1][0], "switch")

    def test_matching_machine_contact_requires_fresh_terminal_proof_for_continuation(self):
        runtime = self.runtime({"actions": [row("next", continuation=PEER)]})
        self.backend.flags["machine_zones"] = [dict(display="screen", shape="edge", edge="left",
                                                     span=[0, 1], peer=PEER)]
        runtime.motion(-20, 0)
        self.assertEqual(self.backend.decisions[-1][0], "switch")
        self.backend.point = (12, 50)
        runtime.motion(12, 0)
        self.backend.point = (0, 50)
        runtime.motion(-20, 0)
        self.assertEqual(self.backend.decisions[-1][0], "switch")
        self.backend.point = (50, 50)
        runtime.motion(-20, 0)
        self.backend.point = (0, 50)
        self.backend.flags["terminal"] = dict(authoritative=True, fresh=True, terminal=True,
                                              topology=1, direction="next")
        runtime.invalidate()
        runtime.motion(-20, 0)
        self.assertEqual(self.backend.decisions[-1][0], "handoff")

    def test_numbered_x11_can_direct_switch_without_a_chord(self):
        self.backend.flags["supported"] = ("numbered",)
        runtime = local_actions.Runtime(self.backend, {"actions": [row(desktop=3)]},
                                        platform="linux_x11", clock=lambda: self.now)
        runtime.motion(-20, 0)
        self.assertEqual(self.backend.decisions[-1][1].action["desktop"], 3)
        self.assertIsNone(self.backend.decisions[-1][1].chord)


if __name__ == "__main__":
    unittest.main()
