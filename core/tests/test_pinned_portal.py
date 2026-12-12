"""Pinned desktop drops preserve ordinary receiver acceptance."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core import peerlist, pinned_portal, protocol
from mac_app import link_state


PEER = b"p" * 16
OTHER = b"q" * 16


class PinnedPortalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name).resolve() / "file.txt"
        self.path.write_text("test", encoding="utf-8")
        self.config = {"enabled": True, "peer_id": protocol.id_text(PEER), "receive_enabled": True}
        self.peers = [{"id": PEER, "name": "Desk", "platform": "windows", "port": 24820,
                       "connected": True, "caps": ["files_v1"]}]
        self.offers = []
        self.allowed = True
        self.capacity = True
        self.policy = pinned_portal.Controller(
            lambda peer, paths: self.offers.append((peer, paths)) or "transfer-1",
            lambda: self.peers, lambda: self.config,
            allowed=lambda: self.allowed, capacity=lambda: self.capacity)

    def test_default_off_and_canonical_destination(self):
        self.assertFalse(pinned_portal.normalise({})["enabled"])
        self.assertFalse(pinned_portal.normalise({})["receive_enabled"])
        self.config.clear()
        self.assertEqual(self.policy.enter()["state"], "hidden")
        self.assertEqual(self.policy.drop([self.path])["state"], "refused")
        self.assertEqual(self.offers, [])

    def test_hover_never_reads_paths_or_prepares_and_copy_drop_offers_exactly_once(self):
        with patch("core.phone_zone._validated_paths", side_effect=AssertionError("hover read")):
            self.assertEqual(self.policy.enter()["state"], "candidate")
            self.assertEqual(self.offers, [])
        result = self.policy.drop([self.path])
        self.assertEqual(result["state"], "sent")
        self.assertEqual(result["transfer_id"], "transfer-1")
        self.assertEqual(self.offers, [(PEER, (self.path,))])
        self.assertEqual(self.policy.drop([self.path])["state"], "refused")
        self.assertEqual(len(self.offers), 1)

    def test_move_drop_and_drop_without_candidate_cannot_send(self):
        self.assertNotEqual(self.policy.enter(copy=False)["state"], "candidate")
        self.policy.enter()
        self.assertEqual(self.policy.drop([self.path], copy=False)["state"], "refused")
        self.assertEqual(self.offers, [])

    def test_destination_change_disconnect_unpair_and_lock_revoke_candidate(self):
        mutations = [lambda: self.config.update(peer_id=protocol.id_text(OTHER)),
                     lambda: self.peers[0].update(connected=False),
                     lambda: self.peers[0].update(paired=False),
                     lambda: setattr(self, "allowed", False),
                     lambda: self.config.update(enabled=False),
                     lambda: self.peers[0].update(caps=[]),
                     lambda: setattr(self, "capacity", False)]
        for mutate in mutations:
            with self.subTest(mutate=mutate):
                self.setUp()
                self.policy.enter()
                mutate()
                self.assertEqual(self.policy.drop([self.path])["state"], "refused")
                self.assertEqual(self.offers, [])

    def test_hide_leave_or_layout_change_invalidates_candidate(self):
        for cancel in (self.policy.invalidate, self.policy.leave,
                       lambda: self.config.update(position="top_left")):
            self.policy.enter()
            cancel()
            self.assertEqual(self.policy.drop([self.path])["state"], "refused")
        self.assertEqual(self.offers, [])

    def test_only_explicit_direct_desktop_is_eligible(self):
        original = dict(self.peers[0])
        for changes in ({"platform": "ios", "port": 0}, {"group_only": True}, {"group_id": "introduced"},
                        {"in_use": False}, {"authenticated": False}, {"port": 0}):
            with self.subTest(changes=changes):
                self.peers = [dict(original, **changes)]
                self.assertEqual(self.policy.enter()["state"], "unavailable")

    def test_path_validation_rejects_folder_missing_file_and_link_whole_selection(self):
        folder = Path(self.temp.name) / "folder"
        folder.mkdir()
        cases = [[self.path, folder], [self.path.with_name("missing")]]
        link = self.path.with_name("link")
        try:
            link.symlink_to(self.path)
            cases.append([link])
        except OSError:
            pass
        for paths in cases:
            self.policy.enter()
            self.assertEqual(self.policy.drop(paths)["state"], "refused")
        self.assertEqual(self.offers, [])

    def test_refused_offer_is_not_reported_as_sent(self):
        self.policy._offer = lambda *_: None
        self.policy.enter()
        self.assertEqual(self.policy.drop([self.path])["state"], "refused")

    def snapshot(self, **changes):
        return dict(id="received-1", direction="receive", state="complete", peer=PEER.hex(),
                    paths=[str(self.path)], name="file.txt", **changes)

    def test_arrival_only_from_trusted_complete_receive_snapshot_once(self):
        snapshot = self.snapshot()
        for state in ("offered", "transferring", "paused", "error", "cancelled"):
            self.assertIsNone(self.policy.received([dict(snapshot, state=state)]))
        self.assertIsNone(self.policy.received([dict(snapshot, direction="send")]))
        self.assertIsNone(self.policy.received([dict(snapshot, paths=[])]))
        result = self.policy.received([snapshot])
        self.assertEqual(result["state"], "arrival")
        self.assertEqual(result["name"], "Desk")
        self.assertIsNone(self.policy.received([snapshot]))

    def test_receive_enable_is_independent_of_sender_toggle_and_no_replay_on_enable(self):
        self.config.update(enabled=False)
        self.assertEqual(self.policy.received([self.snapshot()])["state"], "arrival")
        self.config.update(receive_enabled=False)
        second = dict(self.snapshot(), id="received-2")
        self.assertIsNone(self.policy.received([second]))
        self.config.update(receive_enabled=True)
        self.assertIsNone(self.policy.received([second]))

    def test_arrival_never_redirects_or_grants_a_removed_or_different_peer(self):
        snapshot = dict(self.snapshot(), peer=OTHER.hex())
        self.assertIsNone(self.policy.received([snapshot]))
        self.peers.clear()
        self.assertIsNone(self.policy.received([self.snapshot()]))

    def test_idle_opacity_default_normalisation_and_range_clamping(self):
        self.assertEqual(pinned_portal.normalise({})["idle_opacity"], 30)
        self.assertEqual(pinned_portal.normalise({"enabled": True})["idle_opacity"], 30)
        for invalid in (None, True, False, "30", [], {}, float("nan"), float("inf"), float("-inf")):
            with self.subTest(invalid=invalid):
                self.assertEqual(pinned_portal.normalise({"idle_opacity": invalid})["idle_opacity"], 30)
        self.assertEqual(pinned_portal.normalise({"idle_opacity": -25})["idle_opacity"], 10)
        self.assertEqual(pinned_portal.normalise({"idle_opacity": 0})["idle_opacity"], 10)
        self.assertEqual(pinned_portal.normalise({"idle_opacity": 9})["idle_opacity"], 10)
        self.assertEqual(pinned_portal.normalise({"idle_opacity": 10})["idle_opacity"], 10)
        self.assertEqual(pinned_portal.normalise({"idle_opacity": 44.6})["idle_opacity"], 45)
        self.assertEqual(pinned_portal.normalise({"idle_opacity": 100})["idle_opacity"], 100)
        self.assertEqual(pinned_portal.normalise({"idle_opacity": 150})["idle_opacity"], 100)

    def test_proximity_fade_is_idle_at_rest_rises_smoothly_and_reaches_full_when_near(self):
        rect = (1676, 517, 244, 46)
        cfg = {"idle_opacity": 30}
        self.assertAlmostEqual(pinned_portal.proximity_opacity(cfg, rect, None), 0.30)
        self.assertAlmostEqual(pinned_portal.proximity_opacity(cfg, rect, (1500, 540)), 0.30)
        self.assertAlmostEqual(pinned_portal.proximity_opacity(cfg, rect, (1676 - 72, 540)), 0.30)
        far = pinned_portal.proximity_opacity(cfg, rect, (1676 - 54, 540))
        mid = pinned_portal.proximity_opacity(cfg, rect, (1676 - 36, 540))
        near = pinned_portal.proximity_opacity(cfg, rect, (1676 - 12, 540))
        self.assertGreater(far, 0.30)
        self.assertGreater(mid, far)
        self.assertGreater(near, mid)
        self.assertLess(near, 1.0)
        self.assertAlmostEqual(pinned_portal.proximity_opacity(cfg, rect, (1676, 540)), 1.0)
        self.assertAlmostEqual(pinned_portal.proximity_opacity(cfg, rect, (1750, 540)), 1.0)
        self.assertAlmostEqual(pinned_portal.proximity_opacity(cfg, rect, None, active=True), 1.0)
        self.assertAlmostEqual(pinned_portal.proximity_opacity(cfg, rect, (1200, 200)), 0.30)

    def test_drop_succeeds_at_any_idle_opacity(self):
        for opacity in (10, 30, 65, 100):
            with self.subTest(opacity=opacity):
                self.setUp()
                self.config["idle_opacity"] = opacity
                self.assertEqual(self.policy.enter()["state"], "candidate")
                result = self.policy.drop([self.path])
                self.assertEqual(result["state"], "sent")
                self.assertEqual(self.offers, [(PEER, (self.path,))])

    def test_vernier_flush_edge_geometry_and_long_hostname_expansion(self):
        displays = [{"id": "primary", "primary": True, "name": "Display", "rect": (0, 0, 1920, 1080)}]
        right_rect = pinned_portal.geometry({"position": "right"}, displays)
        self.assertEqual(right_rect, (1920 - 244, (1080 - 46) // 2, 244, 46))
        self.assertEqual(pinned_portal.edge_of("right"), "right")

        left_rect = pinned_portal.geometry({"position": "left"}, displays)
        self.assertEqual(left_rect, (0, (1080 - 46) // 2, 244, 46))
        self.assertEqual(pinned_portal.edge_of("left"), "left")

        top_rect = pinned_portal.geometry({"position": "top"}, displays)
        self.assertEqual(top_rect, ((1920 - 244) // 2, 0, 244, 46))
        self.assertEqual(pinned_portal.edge_of("top"), "top")

        bottom_rect = pinned_portal.geometry({"position": "bottom"}, displays)
        self.assertEqual(bottom_rect, ((1920 - 244) // 2, 1080 - 46, 244, 46))
        self.assertEqual(pinned_portal.edge_of("bottom"), "bottom")

        long_rect = pinned_portal.geometry(
            {"position": "right"}, displays, name="STUDIO-PRODUCTION-LAPTOP-WIN11")
        self.assertGreater(long_rect[2], 244)
        self.assertEqual(long_rect[0] + long_rect[2], 1920)
    def test_idle_linked_controller_is_ready_on_macos_windows_and_linux(self):
        import threading
        import time
        from types import SimpleNamespace
        from core.tests.app_methods import load_methods
        from win_app.pinned_portal_safety import SessionSafety

        mac_os = SimpleNamespace(getuid=lambda: 501)

        class OC_PythonBoolean(int):
            pass

        class OC_PythonDictionary:
            def __init__(self, items):
                self._items = dict(items)
            def get(self, key, default=None):
                return self._items.get(key, default)
            def __bool__(self):
                return bool(self._items)

        peer_entry = {"id": protocol.id_text(PEER), "name": "DESK-WIN11", "platform": "windows",
                      "port": 24820, "in_use": True, "paired": True}
        pinned_cfg = {"enabled": True, "receive_enabled": True, "peer_id": protocol.id_text(PEER),
                      "screen_id": "primary", "position": "right", "size": "standard"}

        session_dict = OC_PythonDictionary({
            "kCGSSessionOnConsoleKey": OC_PythonBoolean(1),
            "kCGSessionLoginDoneKey": OC_PythonBoolean(1),
            "kCGSSessionUserIDKey": mac_os.getuid(),
            "CGSSessionScreenIsLocked": OC_PythonBoolean(0),
        })
        mac_cls = load_methods(
            "mac_app/kvm_bridge_app.py", "ControlWindow",
            ["_pinned_portal_config", "_pinned_portal_peers", "_pinned_portal_allowed",
             "_pinned_portal_offer", "_pinned_portal_policy"],
            {"protocol": protocol, "peerlist": peerlist,
             "Quartz": SimpleNamespace(CGSessionCopyCurrentDictionary=lambda: session_dict)},
        )
        mac_app = mac_cls()
        settings = {"pinned_portal": pinned_cfg, "peers": [peer_entry]}
        mac_app.settings_store = SimpleNamespace(current=lambda: settings)
        stale_promise = SimpleNamespace(contentView=lambda: SimpleNamespace(
            finished=False, queue=SimpleNamespace(operationCount=lambda: 1)))
        mac_app.controller = SimpleNamespace(
            responder=SimpleNamespace(links=lambda: {PEER}),
            _peers_up={},
            file_channel_caps=lambda _peer: frozenset({"files_v1", "files_v2"}),
            file_transfers=SimpleNamespace(offer=lambda *_a, **_kw: "tx-mac", snapshot=lambda: []),
            redirecting=False,
            receiving=False,
            owner=SimpleNamespace(away=False, on=None),
            driver=None,
            crossing_paused=False,
            full_screen_app=None,
            home_hold=SimpleNamespace(blocks=lambda _now: False),
            clock=lambda: 10.0,
            local_actions_backend=SimpleNamespace(suspended=True),
            file_drag=SimpleNamespace(handing_off=False, promises=[stale_promise]),
        )
        self.assertEqual(mac_app._pinned_portal_policy().status(), {
            "state": "ready", "text": "Drop files to DESK-WIN11", "name": "DESK-WIN11", "peer_id": PEER,
        })
        for hidden, label in ((True, "Computer 2"), (False, "DESK-WIN11")):
            settings["hide_addresses"] = hidden
            self.assertEqual(mac_app._pinned_portal_policy().status()["text"], f"Drop files to {label}")
            self.assertEqual(pinned_portal.desktops(mac_app._pinned_portal_peers())[0]["name"], label)

        capture_cls = load_methods("mac_app/portal_capture_mac.py", "_ScreenCaptureKit", ["_session_current"], {"os": mac_os})
        capture_obj = capture_cls()
        capture_obj.q = SimpleNamespace(CGSessionCopyCurrentDictionary=lambda: session_dict)
        self.assertTrue(capture_obj._session_current())

        win_cls = load_methods(
            "win_app/kvm_bridge_win.py", "WindowsApplication",
            ["_pinned_portal_config", "_pinned_portal_peers", "_pinned_portal_allowed",
             "_pinned_portal_offer", "_pinned_portal_policy", "_phone_zone_allowed", "_phone_zone_capacity"],
            {"protocol": protocol, "peerlist": peerlist, "_NATIVE_PLATFORM": "win32", "sys": SimpleNamespace(platform="win32"),
             "desktop_win": SimpleNamespace(_on_default_desktop=lambda: True), "TERMINAL": {"complete", "rejected", "cancelled", "error"},
             "time": time},
        )
        win_app = win_cls()
        win_app._closing = False
        win_app._config = SimpleNamespace(pinned_portal=pinned_cfg)
        win_app.book = SimpleNamespace(peers=lambda: [peer_entry])
        win_app.server = SimpleNamespace(links=lambda: [PEER], owner=None)
        win_app.sender = SimpleNamespace(peers_up=lambda: [PEER], redirecting=False, owner=None,
                                         edges_held=False, crossing_paused=False, full_screen_app=None)
        win_app.file_drag = SimpleNamespace(handing_off=False, native_running=threading.Event())
        win_app.files = SimpleNamespace(snapshot=lambda: [], offer=lambda *_a, **_kw: "tx-win")
        win_app._file_peer_caps = lambda: {PEER: frozenset({"files_v1", "files_v2"})}
        self.assertEqual(win_app._pinned_portal_policy().status(), {
            "state": "ready", "text": "Drop files to DESK-WIN11", "name": "DESK-WIN11", "peer_id": PEER,
        })
        for hidden, label in ((True, "Computer 2"), (False, "DESK-WIN11")):
            win_app._config.hide_addresses = hidden
            self.assertEqual(win_app._pinned_portal_policy().status()["text"], f"Drop files to {label}")
            self.assertEqual(pinned_portal.desktops(win_app._pinned_portal_peers())[0]["name"], label)

        linux_cls = load_methods(
            "win_app/kvm_bridge_win.py", "WindowsApplication",
            ["_pinned_portal_config", "_pinned_portal_peers", "_pinned_portal_allowed",
             "_pinned_portal_offer", "_pinned_portal_policy", "_phone_zone_allowed", "_phone_zone_capacity"],
            {"protocol": protocol, "_NATIVE_PLATFORM": "linux", "sys": SimpleNamespace(platform="linux"),
             "platform_parts": SimpleNamespace(WAYLAND=False),
             "TERMINAL": {"complete", "rejected", "cancelled", "error"}, "time": time},
        )
        linux_app = linux_cls()
        linux_app._closing = False
        linux_app._config = SimpleNamespace(pinned_portal=pinned_cfg)
        linux_app.book = SimpleNamespace(peers=lambda: [peer_entry])
        linux_app.server = SimpleNamespace(links=lambda: [PEER], owner=None)
        linux_app.sender = SimpleNamespace(peers_up=lambda: [PEER], redirecting=False, owner=None,
                                           edges_held=False, crossing_paused=False, full_screen_app=None)
        linux_app.file_drag = SimpleNamespace(handing_off=False, native_running=threading.Event())
        linux_app.files = SimpleNamespace(snapshot=lambda: [], offer=lambda *_a, **_kw: "tx-linux")
        linux_app._file_peer_caps = lambda: {PEER: frozenset({"files_v1", "files_v2"})}
        safety = SessionSafety(check=lambda: True)
        self.addCleanup(safety.close)
        safety.start()
        linux_app._pinned_session_safety = safety
        self.assertEqual(linux_app._pinned_portal_policy().status(), {
            "state": "ready", "text": "Drop files to DESK-WIN11", "name": "DESK-WIN11", "peer_id": PEER,
        })

    def test_genuine_blocks_report_specific_reasons_on_macos_and_windows(self):
        import threading
        import time
        from types import SimpleNamespace
        from core.tests.app_methods import load_methods

        peer_entry = {"id": protocol.id_text(PEER), "name": "DESK-WIN11", "platform": "windows",
                      "port": 24820, "in_use": True, "paired": True}
        pinned_cfg = {"enabled": True, "receive_enabled": True, "peer_id": protocol.id_text(PEER),
                      "screen_id": "primary", "position": "right", "size": "standard"}
        session_state = {"kCGSSessionOnConsoleKey": 1, "kCGSessionLoginDoneKey": 1, "CGSSessionScreenIsLocked": 0}
        mac_cls = load_methods(
            "mac_app/kvm_bridge_app.py", "ControlWindow",
            ["_pinned_portal_config", "_pinned_portal_peers", "_pinned_portal_allowed",
             "_pinned_portal_offer", "_pinned_portal_policy"],
            {"protocol": protocol, "link_state": link_state,
             "Quartz": SimpleNamespace(CGSessionCopyCurrentDictionary=lambda: session_state)},
        )
        mac_app = mac_cls()
        mac_app.settings_store = SimpleNamespace(current=lambda: {"pinned_portal": pinned_cfg, "peers": [peer_entry]})
        mac_app.controller = SimpleNamespace(
            responder=SimpleNamespace(links=lambda: {PEER}),
            _peers_up={},
            file_channel_caps=lambda _peer: frozenset({"files_v1"}),
            file_transfers=SimpleNamespace(offer=lambda *_a, **_kw: "tx", snapshot=lambda: []),
            redirecting=False,
            receiving=False,
            owner=SimpleNamespace(away=False, on=None),
            on_label=None,
            driver=None,
            driver_label=None,
            crossing_paused=False,
            full_screen_app=None,
            home_hold=SimpleNamespace(blocks=lambda _now: False),
            clock=lambda: 10.0,
            file_drag=SimpleNamespace(handing_off=False),
        )
        policy = mac_app._pinned_portal_policy()
        mac_app.controller.redirecting = True
        mac_app.controller.on_label = "DESK-WIN11"
        self.assertEqual(policy.status()["text"], "Files cannot be sent while you are controlling DESK-WIN11.")
        mac_app.controller.redirecting = False
        mac_app.controller.on_label = None

        mac_app.controller.receiving = True
        mac_app.controller.driver_label = "DESK-WIN11"
        self.assertEqual(policy.status()["text"], "Files cannot be sent while DESK-WIN11 is controlling this screen.")
        mac_app.controller.receiving = False
        mac_app.controller.driver_label = None

        mac_app.controller.full_screen_app = "Keynote"
        self.assertEqual(policy.status()["text"], "Files cannot be sent while a full-screen app is in front.")
        mac_app.controller.full_screen_app = None

        mac_app.controller.crossing_paused = True
        self.assertEqual(policy.status()["text"], "Files cannot be sent while crossing is paused.")
        mac_app.controller.crossing_paused = False

        session_state["CGSSessionScreenIsLocked"] = 1
        self.assertEqual(policy.status()["text"], "Files cannot be sent while this screen is locked.")
        session_state["CGSSessionScreenIsLocked"] = 0

        unlocked = [True]
        win_cls = load_methods(
            "win_app/kvm_bridge_win.py", "WindowsApplication",
            ["_pinned_portal_config", "_pinned_portal_peers", "_pinned_portal_allowed",
             "_pinned_portal_offer", "_pinned_portal_policy", "_phone_zone_allowed", "_phone_zone_capacity"],
            {"protocol": protocol, "_NATIVE_PLATFORM": "win32", "sys": SimpleNamespace(platform="win32"),
             "desktop_win": SimpleNamespace(_on_default_desktop=lambda: unlocked[0]),
             "TERMINAL": {"complete", "rejected", "cancelled", "error"}, "time": time},
        )
        win_app = win_cls()
        win_app._closing = False
        win_app._config = SimpleNamespace(pinned_portal=pinned_cfg)
        win_app.book = SimpleNamespace(peers=lambda: [peer_entry])
        win_app._labels_by_id = {PEER: "DESK-WIN11", OTHER: "iPhone"}
        win_app.server = SimpleNamespace(links=lambda: [PEER], owner=None)
        win_app.sender = SimpleNamespace(peers_up=lambda: [PEER], redirecting=False, owner=None,
                                         edges_held=False, crossing_paused=False, full_screen_app=None)
        win_app.file_drag = SimpleNamespace(handing_off=False, native_running=threading.Event())
        win_app.files = SimpleNamespace(snapshot=lambda: [], offer=lambda *_a, **_kw: "tx")
        win_app._file_peer_caps = lambda: {PEER: frozenset({"files_v1"})}
        win_policy = win_app._pinned_portal_policy()

        win_app.sender.redirecting = True
        win_app.sender.owner = PEER
        self.assertEqual(win_policy.status()["text"], "Files cannot be sent while you are controlling DESK-WIN11.")
        win_app.sender.redirecting = False
        win_app.sender.owner = None

        win_app.server.owner = OTHER
        self.assertEqual(win_policy.status()["text"], "Files cannot be sent while iPhone is controlling this screen.")
        win_app.server.owner = None

        win_app.sender.full_screen_app = "Game"
        self.assertEqual(win_policy.status()["text"], "Files cannot be sent while a full-screen app is in front.")
        win_app.sender.full_screen_app = None

        unlocked[0] = False
        self.assertEqual(win_policy.status()["text"], "Files cannot be sent while this screen is locked.")


if __name__ == "__main__":
    unittest.main()
