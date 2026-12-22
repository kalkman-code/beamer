"""Mac first-launch setup offers only needed steps, one at a time, skippable and reopenable."""
from unittest import mock

from mac_app.tests.test_machines_panel import Base
from mac_app.tests.design_offscreen import capture, raster, settle
from mac_app.tests.test_window_geometry import kvm_bridge_app

import setup_card
from core import first_setup


class SetupCardTests(Base):
    def setUp(self):
        super().setUp()
        self.grants = {"access": True, "post_event": True, "listening": True, "screen": True}
        for target, name, key in ((kvm_bridge_app, "accessibility_granted", "access"),
                                  (kvm_bridge_app, "post_event_granted", "post_event"),
                                  (kvm_bridge_app, "input_monitoring_granted", "listening"),
                                  (setup_card, "screen_recording_granted", "screen")):
            patcher = mock.patch.object(target, name, side_effect=lambda key=key: self.grants[key])
            patcher.start()
            self.addCleanup(patcher.stop)
        self.opened = []
        patcher = mock.patch.object(setup_card, "open_settings", side_effect=lambda url: self.opened.append(url) or True)
        self.open_settings = patcher.start()
        self.addCleanup(patcher.stop)
        self.card = self.window.setup_card
        self.window.setup_flow.record.granted = frozenset()

    def unpair(self):
        for peer in list(self.store.current()["peers"]):
            self.store.remove_peer(peer["token"])
        self.window.peers_changed()

    def show(self):
        self.window._select_page("readiness")
        self.card.refresh()
        settle(self.window.window)

    def click(self, button):
        view = button.view
        self.assertFalse(view.isHiddenOrHasHiddenAncestor(), view.title())
        self.assertTrue(view.isEnabled(), view.title())
        self.assertTrue(kvm_bridge_app.AppKit.NSApp.sendAction_to_from_(view.action(), view.target(), view))
        settle(self.window.window)

    def visible(self, button):
        return not button.view.isHiddenOrHasHiddenAncestor()

    def state(self):
        return self.card.title.text, self.card.count.text

    def test_an_unpaired_mac_walks_local_network_then_pairing(self):
        self.unpair()
        self.show()
        self.assertFalse(self.card.view.isHiddenOrHasHiddenAncestor())
        self.assertEqual(self.window._opening_page(None), "readiness")
        self.assertEqual(self.state(), ("Local Network", "Step 1 of 2"))
        self.assertFalse(self.visible(self.card.grant))
        self.click(self.card.local_network)
        self.assertEqual(self.opened, [setup_card.LOCAL_NETWORK_URL])
        # Opening the settings completes the step: macOS reports no Local Network state.
        self.assertEqual(self.state(), ("Pair", "Step 2 of 2"))
        self.assertTrue(self.visible(self.card.cross))
        with mock.patch.object(type(self.window), "_open_computer_pairing", autospec=True) as pairing:
            self.click(self.card.pair)
        pairing.assert_called_once()
        self.click(self.card.skip)
        self.assertTrue(self.card.view.isHiddenOrHasHiddenAncestor())
        again = setup_card.SetupCard(self.window)
        again.refresh()
        self.assertTrue(again.view.isHidden())

    def test_missing_grants_come_first_and_use_the_existing_requests(self):
        self.grants.update(access=False, post_event=False, listening=False, screen=False)
        self.unpair()
        self.show()
        self.assertEqual(self.state(), (setup_card.permission_step_title("accessibility"), "Step 1 of 6"))
        import readiness_page
        readiness_page.refresh(self.window)
        self.assertTrue(self.window.access_button.view.isHiddenOrHasHiddenAncestor())
        if kvm_bridge_app.macos_compat.post_event_shares_accessibility_pane():
            self.assertTrue(self.window.post_event_button.view.isHiddenOrHasHiddenAncestor())
        else:
            self.assertFalse(self.window.post_event_button.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(self.window.input_button.view.isHiddenOrHasHiddenAncestor())
        self.assertTrue(self.window.readiness_setup_again_row.view.isHiddenOrHasHiddenAncestor())
        self.assertNotIn("Mono", self.card.count.view.font().fontName())
        with mock.patch.object(kvm_bridge_app.ApplicationServices, "AXIsProcessTrustedWithOptions") as ax:
            self.click(self.card.grant)
        self.assertEqual(list(ax.call_args.args[0].values()), [True])
        self.grants["access"] = True
        self.card.refresh()
        self.assertEqual(self.state(), ("Control this Mac", "Step 2 of 6"))
        with mock.patch.object(kvm_bridge_app.macos_compat, "post_event") as post_event:
            self.click(self.card.grant)
        self.assertTrue(post_event.call_args.kwargs["request"])
        self.grants["post_event"] = True
        self.card.refresh()
        self.assertEqual(self.state(), ("Input Monitoring", "Step 3 of 6"))
        with mock.patch.object(kvm_bridge_app.macos_compat, "input_monitoring") as monitoring:
            self.click(self.card.grant)
        self.assertTrue(monitoring.call_args.kwargs["request"])
        self.grants["listening"] = True
        self.card.refresh()
        self.assertEqual(self.state(), ("Local Network", "Step 4 of 6"))
        self.click(self.card.skip)
        self.assertEqual(self.state(), ("Screen Recording", "Step 5 of 6"))
        with mock.patch.object(setup_card.Quartz, "CGRequestScreenCaptureAccess", return_value=False) as request:
            self.click(self.card.grant)
            self.assertEqual(self.opened, [])
            # After a relaunch macOS will not ask again, so the first press opens System Settings.
            relaunched = setup_card.SetupCard(self.window)
            relaunched.refresh()
            self.assertEqual(relaunched.current.key, "screen_recording")
            relaunched._grant()
        request.assert_called_once_with()
        self.assertEqual(self.opened, [setup_card.SCREEN_RECORDING_URL])

    def test_repeat_permission_presses_open_the_correct_settings_and_keep_the_step_pending(self):
        self.grants.update(access=False, listening=False)
        self.show()
        pane = setup_card.accessibility_pane_name()
        with mock.patch.object(kvm_bridge_app.ApplicationServices, "AXIsProcessTrustedWithOptions",
                               return_value=False) as ax, \
             mock.patch.object(kvm_bridge_app.macos_compat, "input_monitoring", return_value=False) as monitoring:
            self.click(self.card.grant)
            self.assertEqual(self.card.grant.title, f"Open {pane} settings")
            self.click(self.card.grant)
            self.assertEqual(self.card.current.key, "accessibility")
            self.click(self.window.input_button)
            self.assertEqual(self.window.input_button.title, "Allow…")
            self.grants["access"] = True
            self.card.refresh()
            self.click(self.card.grant)
            self.assertEqual(self.card.current.key, "input_monitoring")
        ax.assert_called_once()
        monitoring.assert_called_once()
        self.assertEqual(self.opened, [setup_card.PERMISSION_URLS["accessibility"],
                                       setup_card.PERMISSION_URLS["input_monitoring"]])
        self.assertEqual(first_setup.SetupRecord(self.card.flow.record.path).asked,
                         {"accessibility", "input_monitoring"})

    def test_local_network_step_stays_open_if_system_settings_did_not_launch(self):
        self.unpair()
        self.show()
        self.open_settings.side_effect = None
        self.open_settings.return_value = False
        self.click(self.card.local_network)
        self.assertEqual(self.card.current.key, "local_network")

    def test_active_permission_step_does_not_repeat_the_permission_row(self):
        self.grants.update(access=False, listening=False)
        self.unpair()
        for appearance in ("light", "dark"):
            for size in ((640, 540), (1227, 800)):
                with self.subTest(appearance=appearance, size=size):
                    self.window.window.setFrame_display_(((100000, 100000), size), False)
                    self.window._apply_appearance(appearance)
                    self.show()
                    access_row = self.window.readiness_permission_rows["accessibility"][0]
                    input_row = self.window.readiness_permission_rows["input_monitoring"][0]
                    self.assertEqual(self.card.current.key, "accessibility")
                    self.assertTrue(access_row.view.isHiddenOrHasHiddenAncestor())
                    self.assertFalse(input_row.view.isHiddenOrHasHiddenAncestor())
                    self.grants["access"] = True
                    self.card.refresh()
                    settle(self.window.window)
                    self.assertEqual(self.card.current.key, "input_monitoring")
                    self.assertFalse(access_row.view.isHiddenOrHasHiddenAncestor())
                    self.assertTrue(input_row.view.isHiddenOrHasHiddenAncestor())
                    self.grants["access"] = False

    def test_permission_steps_render_generic_instructions_instead_of_repeating_readiness_copy(self):
        self.grants.update(access=False, listening=False)
        self.unpair()
        self.show()
        for key in ("accessibility", "input_monitoring"):
            self.assertEqual(self.card.current.key, key)
            actual = self.card.text.view
            actual.layoutSubtreeIfNeeded()
            before = raster(actual)
            before_pixels = (before.pixelsWide(), before.pixelsHigh(), bytes(before.bitmapData()))
            self.card.text.set(text=first_setup.TEXTS[key])
            settle(self.window.window)
            after = raster(actual)
            self.assertEqual((after.pixelsWide(), after.pixelsHigh(), bytes(after.bitmapData())),
                             before_pixels, key)
            self.grants["access" if key == "accessibility" else "listening"] = True
            self.card.refresh()

    def test_skip_setup_hides_every_remaining_step(self):
        self.grants["screen"] = False
        self.show()
        self.click(self.window.setup_again_button)
        self.click(self.card.skip_all)
        self.assertTrue(self.card.view.isHiddenOrHasHiddenAncestor())
        self.assertNotEqual(self.window._opening_page(None), "readiness")

    def test_a_paired_mac_is_not_stopped_by_an_optional_step_but_can_run_setup_again(self):
        self.grants["screen"] = False
        self.show()
        self.assertTrue(self.card.view.isHiddenOrHasHiddenAncestor())
        self.click(self.window.setup_again_button)
        self.assertFalse(self.card.view.isHiddenOrHasHiddenAncestor())
        self.assertEqual(self.state(), ("Screen Recording", "Step 1 of 1"))
        self.assertTrue(self.card.skip.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(self.card.skip_all.view.isHiddenOrHasHiddenAncestor())
        self.assertTrue(self.window.setup_again_note.view.isHidden())
        self.grants["screen"] = True
        self.card.refresh()
        self.assertTrue(self.card.view.isHiddenOrHasHiddenAncestor())
        self.click(self.window.setup_again_button)
        self.assertTrue(self.card.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(self.window.setup_again_note.view.isHiddenOrHasHiddenAncestor())
        self.assertEqual(self.window.setup_again_note.text, first_setup.NOTHING_LEFT)

    def test_single_step_skip_actions_never_cross_fade_together(self):
        self.grants["screen"] = False
        self.show()
        self.click(self.window.setup_again_button)
        self.assertEqual(self.state(), ("Screen Recording", "Step 1 of 1"))
        expected = capture(self.card.view)
        self.card.skip.view.setHidden_(False)
        self.card.skip_all.view.setHidden_(True)
        with mock.patch.object(setup_card.motion, "live", return_value=True), \
                mock.patch.object(setup_card.motion, "_group",
                                  side_effect=lambda _duration, changes, _done=None:
                                  changes() if _duration != setup_card.motion.FADE_OUT else None):
            self.card.refresh()
            self.assertEqual(capture(self.card.view), expected)

    def test_one_refresh_reads_each_privacy_grant_once(self):
        reads = []

        class Counted(dict):
            def __getitem__(self, key):
                reads.append(key)
                return dict.__getitem__(self, key)

        self.grants = Counted(self.grants)
        self.window._select_page("readiness")
        reads.clear()
        for expected in (1, 2):
            self.window._refresh_key = None
            self.window.refresh()
            # Setup card and refresh both ask; one refresh asks TCC once for each grant.
            self.assertEqual({key: reads.count(key) for key in set(reads)},
                             {"access": expected, "post_event": expected, "listening": expected, "screen": expected})

    def test_the_record_sits_beside_the_settings_file(self):
        self.unpair()
        self.show()
        self.click(self.card.skip)
        self.assertTrue(self.store.path.with_name("setup.json").is_file())

    def test_post_event_row_requests_once_then_opens_privacy_settings_and_hides_when_granted(self):
        with mock.patch.object(kvm_bridge_app.macos_compat, "accessibility_pane_variant",
                               return_value="accessibility"):
            self.grants["post_event"] = False
            self.show()
            self.assertEqual(self.window._opening_page(None), "readiness")
            self.assertEqual(self.state(), ("Control this Mac", "Step 1 of 1"))
            # Skip the setup card so the Readiness row itself is shown and exercised directly.
            self.click(self.card.skip_all)
            self.window._refresh_key = None
            self.window.refresh()
            settle(self.window.window)
            self.assertEqual(self.window.post_event_status.text, "Required")
            self.assertEqual(self.window.post_event_button.title, "Allow…")
            post_row = self.window.readiness_permission_rows["post_event"][0]
            with mock.patch.object(kvm_bridge_app.macos_compat, "post_event", return_value=False) as request:
                self.click(self.window.post_event_button)
                self.assertEqual(self.window.post_event_button.title, "Allow…")
                self.assertEqual(self.opened, [])
                # Second click opens inline reset confirmation; Open Settings link opens the pane directly.
                self.click(self.window.post_event_button)
                self.assertFalse(post_row.confirm_box.isHidden())
                self.click(post_row.open_settings_button)
            request.assert_called_once_with(kvm_bridge_app.Quartz, request=True)
            self.assertEqual(self.opened, [setup_card.PERMISSION_URLS["post_event"]])
            self.grants["post_event"] = True
            self.window._refresh_key = None
            self.window.refresh()
            settle(self.window.window)
            self.assertEqual(self.window.post_event_status.text, "Granted")
            self.assertTrue(self.window.post_event_button.view.isHiddenOrHasHiddenAncestor())

    def test_audio_permission_rows_hide_when_unavailable_and_stay_optional_when_available(self):
        # Unavailable by default when controller has no audio_service.
        self.window.controller.audio_service = None
        self.show()
        self.window._refresh_key = None
        self.window.refresh()
        settle(self.window.window)
        for key in ("system_audio", "microphone"):
            row = self.window.readiness_permission_rows[key][0]
            self.assertTrue(row.view.isHiddenOrHasHiddenAncestor(), key)

        # Available: both rows appear with Optional state, never blocking first-run or opening_page.
        state = {"system_audio": "not_determined", "microphone": "denied"}
        requested = []
        adapter = mock.Mock(supported=True)
        adapter.system_audio_permission.side_effect = lambda: state["system_audio"]
        adapter.mic_permission_status.side_effect = lambda: state["microphone"]
        adapter.request_automatic_permission.side_effect = lambda direction, endpoint: requested.append(direction) or True
        self.window.controller.audio_service = mock.Mock(adapter=adapter, available=True)
        self.window._refresh_key = None
        self.window.refresh()
        settle(self.window.window)
        self.assertEqual(self.window._opening_page(None), "overview")
        self.assertTrue(self.card.view.isHiddenOrHasHiddenAncestor())
        for key in ("system_audio", "microphone"):
            row = self.window.readiness_permission_rows[key][0]
            self.assertFalse(row.view.isHiddenOrHasHiddenAncestor(), key)
        self.assertEqual(self.window.system_audio_status.text, "Optional")
        self.assertEqual(self.window.system_audio_button.title, "Allow…")
        self.assertEqual(self.window.microphone_status.text, "Optional")
        self.assertEqual(self.window.microphone_button.title, "Allow…")

        audio_row = self.window.readiness_permission_rows["system_audio"][0]
        mic_row = self.window.readiness_permission_rows["microphone"][0]
        with mock.patch.object(type(self.window), "_start_audio_permission_request",
                               side_effect=lambda _self, _key, direction, requester: requester(direction, ""),
                               autospec=True):
            self.click(self.window.system_audio_button)
            self.assertEqual(requested, ["send"])
            self.assertEqual(self.window.system_audio_button.title, "Allow…")
            # Second click opens inline reset confirmation rather than re-requesting silently.
            self.click(self.window.system_audio_button)
            self.assertFalse(audio_row.confirm_box.isHidden())
            self.assertEqual(requested, ["send"])
            # Clicking already-denied Microphone opens inline reset confirmation instead of silently failing.
            self.click(self.window.microphone_button)
            self.assertFalse(mic_row.confirm_box.isHidden())
            self.assertEqual(requested, ["send"])
            # Secondary Open Settings links open each pane directly.
            self.click(audio_row.open_settings_button)
            self.click(mic_row.open_settings_button)

        self.assertEqual(self.opened, [setup_card.SYSTEM_AUDIO_URL, setup_card.MICROPHONE_URL])
        state["system_audio"] = "ready"
        state["microphone"] = "ready"
        self.window._refresh_key = None
        self.window.refresh()
        settle(self.window.window)
        self.assertEqual(self.window.system_audio_status.text, "Granted")
        self.assertTrue(self.window.system_audio_button.view.isHiddenOrHasHiddenAncestor())
        self.assertEqual(self.window.microphone_status.text, "Granted")
        self.assertTrue(self.window.microphone_button.view.isHiddenOrHasHiddenAncestor())

        # After an earlier grant, a later build swap reporting not_determined surfaces the stale guidance.
        state["system_audio"] = "not_determined"
        self.window._refresh_key = None
        self.window.refresh()
        settle(self.window.window)
        row = self.window.readiness_permission_rows["system_audio"][0]
        self.assertIn("minus button", row.description.text)
        self.assertEqual(self.window.system_audio_button.title, "Allow…")
        self.assertTrue(self.window.system_audio_already_on_button.view.isHiddenOrHasHiddenAncestor())
        self.opened.clear()
        self.click(self.window.system_audio_button)
        self.assertFalse(row.confirm_box.isHidden())
        self.click(row.open_settings_button)
        self.assertEqual(self.opened, [setup_card.SYSTEM_AUDIO_URL])

    def test_readiness_system_audio_already_on_button_marks_stale(self):
        state = {"system_audio": "not_determined", "microphone": "ready"}
        adapter = mock.Mock(supported=True)
        adapter.system_audio_permission.side_effect = lambda: state["system_audio"]
        adapter.mic_permission_status.side_effect = lambda: state["microphone"]
        self.window.controller.audio_service = mock.Mock(adapter=adapter, available=True)
        self.show()
        self.window._refresh_key = None
        self.window.refresh()
        settle(self.window.window)
        self.assertFalse(self.window.system_audio_already_on_button.view.isHiddenOrHasHiddenAncestor())
        self.click(self.window.system_audio_already_on_button)
        settle(self.window.window)
        row = self.window.readiness_permission_rows["system_audio"][0]
        self.assertIn("minus button", row.description.text)
        self.assertEqual(self.window.system_audio_button.title, "Allow…")
        self.assertTrue(self.window.system_audio_already_on_button.view.isHiddenOrHasHiddenAncestor())

    def test_macos_27_pane_wording_matches_each_os_version(self):
        fresh = first_setup.SetupRecord(self.store.path.with_name("wording-fresh.json"))
        asked = first_setup.SetupRecord(self.store.path.with_name("wording-asked.json"))
        asked.asked = frozenset({"accessibility", "post_event", "input_monitoring", "system_audio", "microphone"})
        for version, expected_pane, expected_req in (
            ((26, 0), "Accessibility", "Request Accessibility access…"),
            ((27, 2), "Device Control and Data Access", "Request Device Control and Data Access access…"),
            ((27, 3), "System & App Protection Override", "Request System & App Protection Override access…"),
        ):
            with self.subTest(version=version):
                self.assertEqual(setup_card.accessibility_pane_name(version), expected_pane)
                self.assertEqual(setup_card.permission_step_title("accessibility", version), expected_pane)
                self.assertEqual(setup_card.permission_title(fresh, "accessibility", version=version), expected_req)
                self.assertEqual(setup_card.permission_title(asked, "accessibility", version=version),
                                 f"Open {expected_pane} settings")
                self.assertEqual(setup_card.permission_title(asked, "post_event", version=version),
                                 f"Open {expected_pane} settings")
                self.assertIn(expected_pane, setup_card.post_event_description(version))
