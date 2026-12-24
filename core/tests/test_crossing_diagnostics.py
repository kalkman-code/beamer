"""Run crossing diagnostics in the real adapters without importing GUI toolkits."""

import copy
import logging
import threading
import unittest
from types import MethodType, SimpleNamespace
from unittest.mock import Mock

from core import crossing_gate, key_routes, owner as owner_module, peerlist, protocol, return_edge
from core.tests.test_crossing_follow_adapters import extract


A, B = (protocol.id_text(bytes([value]) * 16) for value in (1, 2))
LOGGER = logging.getLogger(__name__)


class CrossingDiagnosticsTests(unittest.TestCase):
    def adapter(self, platform, names):
        namespace = dict(LOGGER=LOGGER, owner_module=owner_module, protocol=protocol, copy=copy,
                         crossing_gate=crossing_gate, key_routes=key_routes,
                         threading=threading, return_edge=return_edge, crossing=return_edge,
                         peerlist=peerlist, tr=lambda value: value, N_=lambda value: value,
                         WHY_TEXT={}, HOME_REASONS={"not_allowed": "Input refused"},
                         _at_edge=lambda edge: "", feature_flags=SimpleNamespace(
                             HEADLESS_ENABLED=False, VM_DISPLAY_ENABLED=True))
        methods = extract("mac_app/bridge.py" if platform == "mac" else "win_app/sender.py",
                          "KVMController" if platform == "mac" else "LinkSender", names, namespace)
        item = SimpleNamespace(logger=LOGGER, _name_of=lambda peer: "PRIVATE-NAME",
                               _name=lambda peer: "PRIVATE-NAME", _alert=Mock(),
                               _accepts={}, _own_id=protocol.read_id(A), _entries=[],
                               identity=lambda: {"id": protocol.read_id(A)},
                               book=SimpleNamespace(peers=lambda: []))
        for name, method in methods.items():
            setattr(item, name, MethodType(method, item))
        return item, namespace

    def diagnostics(self, callback):
        with self.assertLogs(LOGGER, level="INFO") as logs:
            callback()
        lines = [record.getMessage() for record in logs.records
                 if record.levelno == logging.INFO and record.getMessage().startswith("crossing ")]
        self.assertTrue(lines, "No crossing diagnostic at INFO")
        for value in ("PRIVATE-NAME", A, B, "PRIVATE-EDGE", "PRIVATE-REASON"):
            self.assertNotIn(value, "\n".join(lines))
        return "\n".join(lines)

    def mac(self):
        item, namespace = self.adapter("mac", ("_redirect",))
        item._shortcut_peer = lambda: B
        item._peers_up = {B: SimpleNamespace(live=lambda: True)}
        item.receiving = False
        item._may_send = lambda peer: True
        item._cannot_reach = lambda peer: "PRIVATE-NAME"
        item._barred_here = lambda peer: None
        item._note_clipboard = Mock()
        item.clock = lambda: 10
        item.owner = owner_module.Owner(A, item.clock)
        item.owner.link_up(B, True)
        item.redirecting = False
        item.responder = None
        item._go_after_let_go = Mock()
        item.send_peer_home = lambda: True
        item._return_local = Mock()
        def step(call):
            call(item.owner)
            item.redirecting = item.owner.away
        item._step = step
        return item, namespace

    def pc(self):
        item, namespace = self.adapter("pc", ("_go",))
        item._book = SimpleNamespace(group_input_allowed=lambda peer: True)
        item._owner = owner_module.Owner(A, lambda: 10)
        item._owner.link_up(B, True)
        item.driven = item.session_away = lambda: False
        item.input_mode = "both"
        item.split_send_available = True
        item.input_held = lambda: True
        item._lock = threading.RLock()
        item._note_clipboard = Mock()
        item._queue = Mock()
        item._report = Mock()
        item._display_peer_live = lambda peer: True
        item.push_out = None
        return item, namespace

    def test_mac_offline_edge_notice_does_not_change_the_live_zone(self):
        from mac_app.crossing import CrossingEngine, Ways
        item, _ = self.adapter("mac", ("_explain_edge",))
        item.crossing = CrossingEngine(ways=[
            Ways(A, frozenset({"edge"}), "left", frozenset(), "top_left"),
            Ways(B, frozenset({"edge"}), "right", frozenset(), "top_right")])
        item._current_desktop_bounds = lambda: (0, 0, 800, 600)
        item._current_displays = lambda: [item._current_desktop_bounds()]
        item._crossing_trace_readiness = lambda peer: "ready" if peer == A else "link_down"
        item.on_user_alert = item._alert
        item._blocked_push = crossing_gate.BlockedPush()
        item.cfg = SimpleNamespace()
        item.notch_range = None
        item.quartz = SimpleNamespace(CGEventGetLocation=lambda event: (799, 200),
                                      CGEventGetDoubleValueField=lambda event, axis: (45, 0)[axis],
                                      kCGMouseEventDeltaX=0, kCGMouseEventDeltaY=1)
        item.crossing.feed(799, 200, 45, 0, item._current_desktop_bounds(), 1, ready=lambda peer: peer == A)
        before = vars(item.crossing).copy()
        for _ in range(2):
            item._explain_edge(None)
        item._alert.assert_called_once_with("Beamer", crossing_gate.explanation("offline", "PRIVATE-NAME"))
        self.assertEqual(vars(item.crossing), before)

    def test_mac_start_and_each_preflight_refusal_are_diagnosable(self):
        for reason in ("not_connected", "display_peer_driven", "driver_unreachable", "send_disabled"):
            with self.subTest(reason=reason):
                item, _ = self.mac()
                kwargs = {}
                if reason == "not_connected":
                    item._peers_up = {}
                elif reason in ("display_peer_driven", "driver_unreachable"):
                    item.receiving = True
                    item.send_peer_home = lambda: False
                    if reason == "display_peer_driven":
                        kwargs["display_peer"] = {}
                else:
                    item._may_send = lambda peer: False
                lines = self.diagnostics(lambda: self.assertFalse(item._redirect("PRIVATE-EDGE", .5, B, **kwargs)))
                item._alert.assert_called_once()
                self.assertIn("crossing start", lines)
                self.assertIn("reason=" + reason, lines)

    def test_pc_start_and_each_preflight_refusal_are_diagnosable(self):
        for reason in ("send_disabled", "owner_unavailable", "display_peer_unavailable", "split_unsupported", "capture_unavailable"):
            with self.subTest(reason=reason):
                item, _ = self.pc()
                kwargs = {}
                if reason == "send_disabled":
                    item._book.group_input_allowed = lambda peer: False
                elif reason == "owner_unavailable":
                    item._owner = None
                elif reason == "display_peer_unavailable":
                    item._display_peer_live = lambda peer: False
                    kwargs["display_peer"] = {}
                elif reason == "split_unsupported":
                    item._owner.set_input_mode("mouse")
                    item.split_send_available = False
                else:
                    item.input_held = lambda: False
                lines = self.diagnostics(lambda: self.assertFalse(item._go(protocol.read_id(B), "PRIVATE-EDGE", .5, **kwargs)))
                item._alert.assert_called_once()
                self.assertIn("crossing start", lines)
                self.assertIn("reason=" + reason, lines)

    def test_actual_pending_move_never_claims_authenticated_acceptance(self):
        for platform in ("mac", "pc"):
            with self.subTest(platform=platform):
                name = "_on_moved" if platform == "mac" else "_moved"
                item, _ = self.adapter(platform, (name,))
                item.owner = item._owner = owner_module.Owner(A, lambda: 10)
                peer = B if platform == "mac" else protocol.read_id(B)
                item.owner.link_up(peer, True)
                moved = next(action for action in item.owner.go(peer, "left", .5)
                             if isinstance(action, owner_module.Moved))
                item._display_peer_visit = None
                item.beam_capture = SimpleNamespace(context=None)
                item._last_tap_event_at = None
                item.clock = lambda: 10
                item._repair_lock = threading.RLock()
                item.redirecting = True
                item._move_reason = None
                item._pending_windows_key = None
                item._pin_point = (0, 0)
                item._report_redirecting = Mock()
                lines = self.diagnostics(lambda: getattr(item, name)(moved))
                self.assertIn("result=pending", lines)
                self.assertNotIn("result=accepted", lines)

    def test_unreachable_and_return_reasons_are_private_and_diagnosable(self):
        for platform in ("mac", "pc"):
            name = "_on_unreachable" if platform == "mac" else "_unreachable"
            for reason in ("owned", "busy", "no_answer", "PRIVATE-REASON"):
                with self.subTest(platform=platform, reason=reason):
                    item, _ = self.adapter(platform, (name,))
                    item.links = SimpleNamespace(up=lambda peer: True)
                    lines = self.diagnostics(lambda: getattr(item, name)(owner_module.Unreachable(B, reason)))
                    self.assertIn("result=refused", lines)
                    self.assertIn("reason=" + ("unknown" if reason == "PRIVATE-REASON" else reason), lines)

    def test_pc_deferred_capture_failure_is_reported_at_info(self):
        item, _ = self.pc()
        item.input_held = lambda: False
        callbacks = {}
        def capture(peer, **kwargs):
            callbacks.update(kwargs)
            return True
        item.push_out = capture
        item._go(protocol.read_id(B))
        lines = self.diagnostics(callbacks["on_failed"])
        self.assertIn("result=refused reason=capture_failed", lines)

    def test_each_actual_return_reports_its_reason_without_peer_details(self):
        for platform in ("mac", "pc"):
            name = "_on_moved" if platform == "mac" else "_moved"
            for reason in ("asked", "switch", "no_answer", "not_allowed", "link_lost", "PRIVATE-REASON"):
                with self.subTest(platform=platform, reason=reason):
                    item, _ = self.adapter(platform, (name,))
                    item._display_peer_visit = None
                    item.beam_capture = SimpleNamespace(context=None)
                    item._local_cleanup = Mock()
                    item._pending_windows_key = None
                    item._pin_point = None
                    item._ignore_gate = SimpleNamespace(reset=Mock())
                    item._lock = threading.RLock()
                    item._arm_locked = Mock()
                    item._models = []
                    item._report_redirecting = Mock()
                    item._report_arrival = Mock()
                    item._arrive = Mock()
                    lines = self.diagnostics(lambda: getattr(item, name)(
                        owner_module.Moved(None, B, reason, "PRIVATE-EDGE")))
                    self.assertIn("crossing return", lines)
                    self.assertIn("reason=" + ("unknown" if reason == "PRIVATE-REASON" else reason), lines)
                    if reason in ("no_answer", "not_allowed"):
                        self.assertIn("result=refused", lines)

    def test_deferred_let_go_failures_are_reported_at_info(self):
        for platform in ("mac", "pc"):
            name = "_go_after_let_go"
            for stopped in (False, True):
                with self.subTest(platform=platform, stopped=stopped):
                    methods = (name, "_drag19_pending_owner_trace_fields") if platform == "mac" else (name,)
                    item, namespace = self.adapter(platform, methods)
                    item._drag19_pending_owner_request = None
                    item._drag19_trace_owner_state = Mock()
                    item._stop_event = item.stop_event = SimpleNamespace(is_set=lambda: stopped)
                    item._clock = lambda: 10
                    item.driven = lambda: True
                    item.send_peer_home = lambda: True
                    item.redirecting = False
                    item.receiving = True
                    item._letting_go = False
                    item._go_generation = 1
                    namespace["LET_GO_WAIT_SECONDS"] = 0
                    namespace["time"] = SimpleNamespace(monotonic=lambda: 10)
                    namespace["threading"] = SimpleNamespace(Thread=lambda **kwargs: SimpleNamespace(start=kwargs["target"]))
                    callback = (lambda: item._go_after_let_go(None, None, peer=B)) if platform == "mac" else (
                        lambda: item._go_after_let_go(B, None, None))
                    lines = self.diagnostics(callback)
                    self.assertIn("result=refused reason=" + ("stopped" if stopped else "let_go_timeout"), lines)

    def test_pc_accepted_result_ignores_stale_ack(self):
        item, _ = self.adapter("pc", ("on_message",))
        item._owner = owner_module.Owner(A, lambda: 10)
        peer = protocol.read_id(B)
        item._owner.link_up(peer, True)
        item._owner.go(peer)
        item._book = SimpleNamespace(group_payload_allowed=lambda *args: True)
        item._lock = threading.RLock()
        item._note_clipboard = Mock()
        item._queue = Mock()
        item._report = Mock()
        with self.assertNoLogs(LOGGER, level="INFO"):
            item.on_message(peer, {"type": protocol.MSG_ACCEPT, "data": {"route": 999}})
        lines = self.diagnostics(lambda: item.on_message(peer, {
            "type": protocol.MSG_ACCEPT, "data": {"route": item._owner.route}}))
        self.assertIn("result=accepted", lines)

    def test_mac_accepted_result_requires_matching_wait_and_route(self):
        item, namespace = self.adapter("mac", ("_link_message", "_step"))
        namespace["group_runtime"] = SimpleNamespace(MESSAGE_TYPES=())
        namespace["clipboard_sync"] = SimpleNamespace(MESSAGE="clipboard_bundle")
        item.owner = owner_module.Owner(A, lambda: 10)
        item.owner.link_up(B, True)
        item.owner.go(B)
        item.book.group_payload_allowed = lambda *args: True
        item._note_clipboard = Mock()
        item._owner_lock = threading.RLock()
        item._effects_lock = threading.RLock()
        item.crossing = SimpleNamespace(resistance_px=120)
        item._execute = lambda actions: actions
        item._apply_effects = Mock()
        link = SimpleNamespace(peer_id=B)
        item._peers_up = {B: link}
        # A refused onward request can clear a wait while retaining the same peer.
        with self.assertNoLogs(LOGGER, level="INFO"):
            item._step(lambda owner: owner.switch(B, {"route": owner.route, "next": "unavailable"}))
        item.owner.go(None)
        item.owner.go(B)
        with self.assertNoLogs(LOGGER, level="INFO"):
            item._link_message(link, {"type": protocol.MSG_ACCEPT, "data": {"route": 999}})
        lines = self.diagnostics(lambda: item._link_message(link, {
            "type": protocol.MSG_ACCEPT, "data": {"route": item.owner.route}}))
        self.assertIn("result=accepted", lines)


if __name__ == "__main__":
    unittest.main()
