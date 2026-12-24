import unittest
from unittest import mock

from core import audio_macos, audio_windows, protocol
from core.audio_page_model import audio_page_model, audio_switch_model
from core.audio_product import ROUTE_FOLLOW, ROUTE_LOCAL, desktop_preferences
from core.audio_service import AudioService
from core.tests import made_up_time
from core.tests.test_audio_control_visits import ControlVisitFixture

SENDING = "Sending sound needs Windows 11."
REMOTE = "Studio PC can’t send sound. Sending sound needs Windows 11."
MAC = "Sound needs macOS 14.2 or later."


class WindowsBuilds(unittest.TestCase):
    def test_only_a_windows_10_build_is_too_old(self):
        for build, expected in ((None, ""), (17763, "windows_11_required"), (19045, "windows_11_required"),
                                (20348, "windows_11_required"), (22000, ""), (26100, "")):
            with self.subTest(build=build), \
                    mock.patch.object(audio_windows, "windows_build_number", return_value=build):
                adapter = audio_windows.WindowsAudioAdapter("synthetic.exe")
                adapter._available = lambda: True
                adapter.enumerate_outputs = adapter.enumerate_mic_inputs = lambda *_: []
                self.assertEqual(adapter.sound_limit, expected)
                self.assertEqual(adapter.snapshot_automatic("controlled")["sound_limit"], expected)


class MacVersions(unittest.TestCase):
    def service(self, version, supported):
        with mock.patch("core.audio_service.library_path", return_value="test-codec"):
            service = AudioService(platform="macos", feature_enabled=True, adapter=audio_macos.MacAudioAdapter(
                "missing", supported=supported, mac_version=version))
        self.addCleanup(service.close)
        return service

    def test_only_macos_before_14_2_says_so(self):
        peer = protocol.id_text(bytes([2]) * 16)
        settings = dict(name="Mac", peers=[dict(id=peer, name="Studio PC", platform="windows")],
                        audio_follow=desktop_preferences(None))
        for version, supported, shown in (((13, 6), False, True), ((14, 1), False, True),
                                          ((14, 2), True, False), ((14, 2), False, False), ((0, 0), False, False)):
            with self.subTest(version=version, supported=supported):
                service = self.service(version, supported)
                sound = audio_page_model(settings, service)[2]
                model = audio_switch_model(settings, service, "macos", state=service.snapshot(discover=False))
                self.assertEqual(sound.message == MAC, shown)
                self.assertEqual(MAC in (model.local_row.status, model.peer_rows[0].status), shown)
                self.assertEqual(service.snapshot(discover=False)["unavailable_reason"] == MAC, shown)
                if shown:
                    self.assertEqual((sound.action, model.local_row.action, model.peer_rows[0].action), ("", "", ""))


@made_up_time.each_test
class WindowsTenVisit(ControlVisitFixture):
    def setUp(self):
        super().setUp()
        self.settings = dict(name="Desk", audio_follow=desktop_preferences(None),
                             peers=[dict(id=self.b_id, name="Studio PC", platform="windows")])

    def limit(self, build):
        limit = audio_windows.windows_sound_limit(build)
        self.b.adapter.sound_limit = limit
        original = self.b.adapter.snapshot
        self.b.adapter.snapshot = lambda: dict(original(), sound_limit=limit)
        if limit:
            self.a.links["a"].peer_caps |= {protocol.WINDOWS_11_SOUND_CAPABILITY}

    def test_both_computers_say_which_one_needs_windows_11(self):
        self.limit(19045)
        notices = []
        self.a.notice = notices.append
        self.a.configure(self.settings["audio_follow"], self.settings["peers"])
        self.confirm(1)
        self.until(lambda: self.a.automatic_status()["rows"].get("sound", {}).get("state") == "blocked"
                   and self.b.automatic_status()["rows"].get("sound", {}).get("state") == "blocked")
        there = audio_page_model(self.settings, self.a)[2]
        here = audio_page_model(dict(self.settings, peers=[dict(id=self.a_id, name="Desk", platform="windows")]), self.b)[2]
        self.assertEqual((there.message, there.action), (REMOTE, ""))
        self.assertEqual((here.message, here.action), (SENDING, ""))
        self.until(lambda: notices)
        self.assertEqual(notices, [REMOTE])

    def test_a_windows_10_pc_is_not_told_to_change_play_on(self):
        for build, expected in ((19045, "windows_11_required"), (22631, "play_on_here")):
            with self.subTest(build=build):
                self.limit(build)
                self.b.product.automatic = (self.a_id, "controlled")
                self.b.product.snapshot = self.b.adapter.snapshot()
                self.b.product.settings = desktop_preferences(None)
                with mock.patch.object(self.b.product, "_visit_send_blocker", return_value="play_on_here"):
                    self.assertEqual(self.b.product.automatic_blocker("send", self.a_id), expected)

    def test_windows_11_still_sends_sound(self):
        self.limit(22631)
        self.confirm(1)
        self.until(lambda: self.a.automatic_status()["rows"]["sound"]["state"] == "live")

    def test_an_older_beamer_is_sent_a_reason_it_knows(self):
        self.assertIn(self.b._wire_blocker("windows_11_required"), protocol.AUDIO_BLOCKERS)


class AudioPageRows(unittest.TestCase):
    PEER = protocol.id_text(bytes([2]) * 16)

    def model(self, *, here="", there="", play_on=ROUTE_LOCAL, connected=True):
        service = mock.Mock(spec=["automatic_status", "hear_prompt", "switch_status", "snapshot", "sound_limit"])
        service.sound_limit = here
        service.automatic_status.return_value = dict(peer="", state="", role=None, rows={})
        service.hear_prompt.return_value = None
        service.snapshot.return_value = {}
        service.switch_status.return_value = dict(available=True, peer_links={self.PEER: dict(
            connected=connected, switch_capable=True, approved=True, sound_limit=there)})
        settings = dict(name="Desk", peers=[dict(id=self.PEER, name="Studio PC", platform="windows")],
                        audio_follow=desktop_preferences(dict(local_route=play_on, peer_routes={
                            self.PEER: dict(play_on=ROUTE_LOCAL)})))
        return audio_switch_model(settings, service, "windows")

    def test_a_windows_10_pc_says_it_only_where_it_was_asked_to_send(self):
        for play_on, shown in ((self.PEER, True), (ROUTE_FOLLOW, True), (ROUTE_LOCAL, False)):
            with self.subTest(play_on=play_on):
                row = self.model(here="windows_11_required", play_on=play_on).local_row
                self.assertEqual((row.status == SENDING, row.action), (shown, ""))
                self.assertNotEqual(self.model(play_on=play_on).local_row.status, SENDING)

    def test_the_other_computer_names_the_windows_10_pc(self):
        row = self.model(there="windows_11_required").peer_rows[0]
        self.assertEqual((row.status, row.action), (REMOTE, ""))
        self.assertNotEqual(self.model().peer_rows[0].status, REMOTE)
        self.assertIn("offline", self.model(there="windows_11_required", connected=False).peer_rows[0].status)


class Offer(unittest.TestCase):
    def test_the_mark_travels_only_in_the_extended_offer_between_desktops(self):
        caps = [protocol.WINDOWS_11_SOUND_CAPABILITY, "clipboard"]
        self.assertIn(protocol.WINDOWS_11_SOUND_CAPABILITY, protocol.caps_for_peer(caps, "macos", extended=True))
        for platform, extended in (("macos", False), ("ios", True)):
            self.assertNotIn(protocol.WINDOWS_11_SOUND_CAPABILITY,
                             protocol.caps_for_peer(caps, platform, extended=extended))


if __name__ == "__main__":
    unittest.main()
