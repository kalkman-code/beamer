from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import sender
import kvm_bridge_win
from core import protocol, return_edge, headless_routes, owner
from kvm_bridge_win import WindowsApplication, app_config
from links_rig import B, Rig


class HeadlessSenderTests(unittest.TestCase):
    def setUp(self):
        enabled = mock.patch.object(kvm_bridge_win.feature_flags, "HEADLESS_ENABLED", True)
        enabled.start()
        self.addCleanup(enabled.stop)

    def test_focus_forwarding_preserves_display_peer_and_headless_binding(self):
        from core.tests.test_headless_media_security import MODE
        rig = Rig()
        own_id = bytes.fromhex("102132435465768798a9bacbdcedfe0f")
        display_peer = {
            "peer": protocol.id_text(own_id), "kind": "edge", "display": "9",
            "side": "left", "target_display": "0", "target_side": "right",
            "contact_span": [0, 1], "target_span": [0, 1],
        }
        binding = dict(visit_id="55" * 16, output_id="66" * 16, display_id="9",
                       mode=MODE, generation=1)
        state = owner.Owner(own_id, lambda: 1000.0)
        state.link_up(B, True)
        focus = next(action for action in state.go(
            B, edge="right", offset=0.5, display="9", side="left",
            display_peer=display_peer, headless_binding=binding,
        ) if isinstance(action, owner.Send)).message

        rig.sender._send(B, focus)

        sent = [message for peer, message in rig.links.sent
                if peer == B and message["type"] == protocol.MSG_FOCUS][-1]
        self.assertEqual(sent["data"]["display"], "9")
        self.assertEqual(sent["data"]["side"], "left")
        self.assertEqual(sent["data"]["display_peer"], display_peer)
        self.assertEqual(sent["data"]["headless_binding"], binding)

    def test_viewer_factory_schedules_native_calls_on_gui_bridge(self):
        window = SimpleNamespace(
            sender=SimpleNamespace(_owner=object(), _queue=mock.Mock()),
            bridge=SimpleNamespace(headless_callback=SimpleNamespace(emit=mock.Mock())),
            _restore_headless_lease=mock.Mock(),
        )
        with mock.patch("core.headless_runtime.ViewerRuntime") as runtime_type, \
                mock.patch.dict(sys.modules, {"headless_viewer": SimpleNamespace(HeadlessViewer=mock.Mock())}), \
                mock.patch.object(kvm_bridge_win.platform_parts, "injector",
                                  SimpleNamespace(release_all=mock.Mock()), create=True):
            WindowsApplication.create_headless_viewer_runtime(window, object(), object())

        self.assertIs(runtime_type.call_args.kwargs["schedule_native"],
                      window.bridge.headless_callback.emit)

    def test_headless_callback_connection_is_queued_to_gui_thread(self):
        signal = mock.Mock()
        window = SimpleNamespace(
            bridge=SimpleNamespace(headless_callback=signal),
            _run_headless_callback=mock.Mock(),
        )

        WindowsApplication._connect_headless_callback(window)

        receiver, connection = signal.connect.call_args.args
        self.assertTrue(callable(receiver))
        self.assertEqual(connection, kvm_bridge_win.Qt.ConnectionType.QueuedConnection)

    def test_sender_tick_does_not_tick_coordinated_viewer_off_gui_thread(self):
        link_sender = object.__new__(sender.LinkSender)
        runtime = mock.Mock()
        link_sender._headless_runtime = runtime
        link_sender._headless_pending = None
        link_sender._headless_route = None
        link_sender.headless_service = object()
        link_sender._owner = None

        sender.LinkSender.tick(link_sender)

        runtime.tick.assert_not_called()

    def test_viewer_setup_restores_saved_codec_choice(self):
        class Combo:
            def __init__(self):
                self.items = []
                self.index = 0
                self.currentIndexChanged = SimpleNamespace(connect=lambda _callback: None)

            def count(self):
                return len(self.items)

            def itemData(self, index):
                return self.items[index][1]

            def itemText(self, index):
                return self.items[index][0]

            def clear(self):
                self.items = []
                self.index = -1

            def blockSignals(self, _blocked):
                return False

            def setAccessibleName(self, _name):
                pass

            def setToolTip(self, _text):
                pass

            def setMinimumContentsLength(self, length):
                self.minimum_contents_length = length

            def setMaximumWidth(self, width):
                self.maximum_width = width

            def addItem(self, label, value):
                self.items.append((label, value))

            def findData(self, value):
                return next((index for index, (_label, item) in enumerate(self.items)
                             if item == value), -1)

            def setCurrentIndex(self, index):
                self.index = index

            def currentData(self):
                return self.items[self.index][1] if 0 <= self.index < len(self.items) else None

        class Module:
            def __init__(self, _title, **_options):
                self.body = SimpleNamespace(addWidget=lambda _widget: None)

        class Control:
            def __init__(self, *_args):
                self.clicked = SimpleNamespace(connect=lambda _callback: None)
                self.toggled = SimpleNamespace(connect=lambda _callback: None)

            def setEnabled(self, _enabled):
                pass

            def setChecked(self, _checked):
                pass

        peer = protocol.id_text(bytes.fromhex("00112233445566778899aabbccddeeff"))
        current = SimpleNamespace(
            machine_id="local", peers=[], layout={}, headless_viewer_enabled=True,
            headless_session={"peer_id": peer, "source_display": "display-1", "side": "left",
                              "mode": {"codec": "h264"}},
        )
        window = SimpleNamespace(
            _config=current,
            _peer_entries=[{"id": peer, "platform": "macos"}], _own_display_map={},
            _profile_machine_name=lambda _profile, _peer: "Mac",
            _refresh_own_displays=lambda: setattr(
                window, "_own_display_map", {"display-1": SimpleNamespace(x=0, y=0, width=1920, height=1080)}),
            _row=lambda *_items: object(), _configure_headless_from_controls=lambda: None,
            _set_headless_viewer_enabled=lambda _enabled: None,
        )
        window._headless_viewer_availability = lambda *_args: WindowsApplication._headless_viewer_availability(window)
        window._refresh_headless_viewer_controls = lambda: WindowsApplication._refresh_headless_viewer_controls(window)
        widgets = kvm_bridge_win.widgets
        with (mock.patch.object(kvm_bridge_win, "QComboBox", Combo),
              mock.patch.object(kvm_bridge_win, "QPushButton", Control),
              mock.patch.object(widgets, "Module", Module),
              mock.patch.object(widgets, "Switch", Control),
              mock.patch.object(widgets, "label", side_effect=lambda *args, **kwargs: object()),
              mock.patch.object(kvm_bridge_win.peerlist, "desktops", return_value=[{"id": peer,
                                                                                     "platform": "macos"}])):
            WindowsApplication._headless_viewer_module(window, current)

        self.assertEqual(window.headless_viewer_codec.currentData(), "h264")
        for choice in (window.headless_viewer_peer, window.headless_viewer_output,
                       window.headless_viewer_side, window.headless_viewer_codec):
            self.assertEqual(choice.minimum_contents_length, 12)
            self.assertEqual(choice.maximum_width, 320)

    def test_setup_controls_derive_exact_half_scale_mode_for_selected_output(self):
        from kvm_bridge_win import QApplication

        selected = lambda value: SimpleNamespace(currentData=lambda: value)
        switch = SimpleNamespace(blockSignals=mock.Mock(), setChecked=mock.Mock())
        window = SimpleNamespace(
            headless_viewer_output=selected("1"),
            headless_viewer_peer=selected("peer"),
            headless_viewer_side=selected("left"),
            headless_viewer_switch=switch,
            _headless_mode=WindowsApplication._headless_mode,
            _own_display_map={"1": SimpleNamespace(x=0, y=0, width=1920, height=1080)},
            install_headless_session=mock.Mock(return_value=True),
        )
        geometry = SimpleNamespace(x=lambda: 0, y=lambda: 0, width=lambda: 1920, height=lambda: 1080)
        screen = SimpleNamespace(geometry=lambda: geometry, devicePixelRatio=lambda: 2.0)
        application = SimpleNamespace(screens=lambda: [screen])

        with mock.patch.object(QApplication, "instance", return_value=application):
            self.assertTrue(WindowsApplication._configure_headless_from_controls(window))

        saved = window.install_headless_session.call_args.args[0]
        self.assertEqual(saved["source_display"], "1")
        self.assertEqual(saved["side"], "left")
        self.assertEqual(saved["mode"]["width"], 3840)
        self.assertEqual(saved["mode"]["height"], 2160)
        self.assertEqual(saved["mode"]["scale"], 2)
        self.assertEqual(saved["mode"]["level"], "5.2")

    def test_h264_compatibility_mode_uses_supported_30_fps_profile(self):
        mode = WindowsApplication._headless_mode(1920, 1080, codec="h264")
        self.assertEqual(mode["codec"], "h264")
        self.assertEqual(mode["profile"], "high")
        self.assertEqual(mode["level"], "4.2")
        self.assertEqual(mode["cadence"], 30)
        self.assertEqual(mode["rate_bps"], 10_000_000)

    def test_setup_controls_store_selected_h264_compatibility_mode(self):
        from kvm_bridge_win import QApplication

        selected = lambda value: SimpleNamespace(currentData=lambda: value)
        window = SimpleNamespace(
            headless_viewer_output=selected("1"), headless_viewer_peer=selected("peer"),
            headless_viewer_side=selected("left"), headless_viewer_codec=selected("h264"),
            headless_viewer_switch=SimpleNamespace(blockSignals=mock.Mock(), setChecked=mock.Mock()),
            _headless_mode=WindowsApplication._headless_mode,
            _own_display_map={"1": SimpleNamespace(x=0, y=0, width=1920, height=1080)},
            install_headless_session=mock.Mock(return_value=True),
        )
        geometry = SimpleNamespace(x=lambda: 0, y=lambda: 0, width=lambda: 1920, height=lambda: 1080)
        screen = SimpleNamespace(geometry=lambda: geometry, devicePixelRatio=lambda: 1.0)

        with mock.patch.object(QApplication, "instance", return_value=SimpleNamespace(screens=lambda: [screen])):
            self.assertTrue(WindowsApplication._configure_headless_from_controls(window))

        self.assertEqual(window.install_headless_session.call_args.args[0]["mode"]["codec"], "h264")
        self.assertEqual(window.install_headless_session.call_args.args[0]["mode"]["cadence"], 30)

    def test_install_headless_session_validates_and_persists_before_enabling(self):
        config = app_config.default_config()
        config.machine_id = protocol.id_text(bytes.fromhex("102132435465768798a9bacbdcedfe0f"))
        valid_mode = {
            "width": 1920, "height": 1080,
            "visible": {"x": 0, "y": 0, "width": 1920, "height": 1080},
            "scale": 2, "codec": "hevc", "profile": "main", "level": "4.1",
            "cadence": 60, "rate_bps": 20_000_000,
            "max_access_unit": 4 * 1024 * 1024, "colour": "bt709-sdr420-8",
        }
        candidate = {
            "role": "viewer", "peer_id": protocol.id_text(bytes.fromhex("00112233445566778899aabbccddeeff")),
            "mode": valid_mode, "source_display": "0", "side": "right",
            "contact_span": [0, 1], "target_span": [0, 1],
        }
        window = SimpleNamespace(
            _config=config, _persist=mock.Mock(return_value=True),
            _configure_headless_session=mock.Mock(return_value=True),
            sender=SimpleNamespace(_headless_runtime=None, update_config=mock.Mock()),
            _own_display_map={"0": object()},
            _peer_entries=[{"id": candidate["peer_id"], "platform": "macos"}],
        )

        result = WindowsApplication.install_headless_session(window, candidate)

        self.assertTrue(result)
        self.assertTrue(config.headless_viewer_enabled)
        self.assertEqual(config.headless_session, candidate)
        window._persist.assert_called_once_with()
        window._configure_headless_session.assert_called_once_with(config)

    def test_bootstrap_installs_session_coordinator_on_both_link_directions(self):
        settings = {"peer_id": "configured-peer", "mode": {"codec": "hevc"}}
        config = SimpleNamespace(headless_viewer_enabled=True, headless_session=settings)
        coordinator = mock.Mock()
        coordinator.service = object()
        window = SimpleNamespace(
            _identity=lambda: {"caps": ["displays", "display_peer_v1", "headless_display_v1"]},
            server=SimpleNamespace(_headless_service=None),
            sender=SimpleNamespace(headless_service=None, _queue=mock.Mock()),
            bridge=SimpleNamespace(headless_callback=SimpleNamespace(emit=mock.Mock())),
            headless_timer=mock.Mock(),
            create_headless_viewer_runtime=mock.Mock(),
            install_headless_viewer=mock.Mock(),
            _headless_route=mock.Mock(),
        )

        with mock.patch("core.headless_runtime.SessionCoordinator", return_value=coordinator):
            self.assertTrue(WindowsApplication._configure_headless_session(window, config))

        self.assertIs(window.server._headless_service, coordinator)
        self.assertIs(window.sender.headless_service, coordinator)
        window.sender._queue.assert_called_once_with([])
        self.assertIsNot(window.server._headless_service, coordinator.service)

    def test_offer_route_matches_protocol_identity_hex_to_saved_text_identity(self):
        host_id = bytes.fromhex("102132435465768798a9bacbdcedfe0f")
        peer_id = bytes.fromhex("00112233445566778899aabbccddeeff")
        mode = {"width": 1920, "height": 1080}
        saved = {
            "peer_id": protocol.id_text(peer_id), "mode": mode,
            "source_display": "0", "side": "right", "contact_span": [0, 1],
            "target_span": [0, 1],
        }
        offer = {"source": peer_id.hex(), "mode": saved["mode"], "display": "remote-0"}
        window = SimpleNamespace(
            _config=SimpleNamespace(headless_viewer_enabled=True, machine_id=protocol.id_text(host_id)),
            sender=SimpleNamespace(
                _cached_display_map=lambda: {"0": SimpleNamespace(x=0, y=0, width=1920, height=1080)},
                _display_peer_live=lambda peer: peer == peer_id,
                display_peer_input_reason=lambda: "", crossing_paused=False, full_screen_app=None,
            ),
        )

        route = WindowsApplication._headless_route(window, headless_routes, saved, offer)

        self.assertIsNotNone(route)
        self.assertEqual(route["zone"]["peer"], protocol.id_text(peer_id))

    def test_active_route_crossing_closes_viewer_instead_of_forwarding_motion(self):
        link_sender = object.__new__(sender.LinkSender)
        runtime = mock.Mock(local_input_suppressed=True)
        route = {"zone": {"peer": "00112233445566778899aabbccddeeff"}}
        model = mock.Mock()
        model._at_edge.return_value = True
        model.feed.return_value = SimpleNamespace(
            action=return_edge.CROSS, pressure=1.0, offset=0.5, edge="right")
        desktop = mock.Mock()
        desktop.cursor_position.return_value = (1279, 360)
        link_sender._headless_runtime = runtime
        link_sender._headless_route = route
        link_sender._headless_model = model
        link_sender.crossing_paused = False
        link_sender.incoming_crossing_held = lambda: False
        link_sender.drawing_hold = False
        link_sender._home_hold = None
        link_sender._buttons_held = set()
        link_sender._clock = lambda: 1.0
        link_sender._setting = lambda _name, fallback: fallback
        link_sender._desktop_module = lambda: desktop
        link_sender._cached_monitors = lambda: object()
        link_sender._cached_display_map = lambda: object()
        link_sender._notify_pressure = mock.Mock()

        with mock.patch.object(link_sender, "_pressure_model", None, create=True):
            consumed = sender.LinkSender._headless_return_crossing(link_sender, 1, 0)

        self.assertTrue(consumed)
        runtime.close.assert_called_once_with("return_edge")
        runtime.input.assert_not_called()

    def test_accepted_route_is_installed_as_a_private_copy(self):
        rig = Rig()
        runtime = SimpleNamespace(begin=mock.Mock())
        route = {"peer": protocol.id_text(B), "contact_span": [0, 1]}
        offer = {"modes": [{"width": 1920, "height": 1080}]}

        with mock.patch.object(rig.sender, "_setting", return_value=True), \
                mock.patch.object(rig.sender, "_headless_rebuild_model"):
            installed = rig.sender.install_headless_viewer(
                runtime, route=route, offer=offer, reciprocal_accepted=True)

        self.assertTrue(installed)
        pending = rig.sender._headless_pending
        self.assertEqual(pending["route"], route)
        self.assertEqual(pending["offer"], offer)
        self.assertIsNot(pending["route"]["contact_span"], route["contact_span"])
        self.assertIsNot(pending["offer"]["modes"], offer["modes"])

    def test_crossing_into_pending_headless_route_installs_private_active_copy(self):
        caps = ("headless_display_v1", "display_peer_v1", "displays")
        rig = Rig(cursor=(1919, 500), headless_viewer_enabled=True)
        rig.links.caps_of[B] = frozenset(caps)
        rig.sender._identity = lambda: {"caps": list(caps)}
        rig.sender.headless_begin = mock.Mock(return_value=True)
        route = {"zone": {"peer": protocol.id_text(B), "kind": "edge", "contact_span": [0, 1]}}
        offer = {"modes": [{"width": 1920, "height": 1080}]}
        model = mock.Mock(edge="right")
        model._at_edge.return_value = True
        model.feed.return_value = SimpleNamespace(
            action=return_edge.CROSS, pressure=1.0, offset=0.5, edge="right")
        rig.sender._headless_pending = {
            "runtime": SimpleNamespace(begin=mock.Mock()),
            "route": route, "offer": offer, "reciprocal_accepted": True,
        }
        rig.sender._headless_model = model

        with mock.patch.object(rig.sender, "_headless_rebuild_model") as rebuild:
            consumed = rig.sender._press_display_peer(1, 0)

        self.assertTrue(consumed)
        rig.sender.headless_begin.assert_called_once_with(
            route, offer, edge_offset=0.5, pin=(1919, 500))
        self.assertIsNone(rig.sender._headless_pending)
        self.assertEqual(rig.sender._headless_route, route)
        self.assertIsNot(rig.sender._headless_route["zone"], route["zone"])
        self.assertIsNot(rig.sender._headless_route["zone"]["contact_span"],
                         route["zone"]["contact_span"])
        rebuild.assert_called()


if __name__ == "__main__":
    unittest.main()
