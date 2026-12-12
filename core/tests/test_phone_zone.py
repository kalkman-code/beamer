import base64
import tempfile
import unittest
from pathlib import Path

from core.phone_zone import (
    POSITION_NAMES,
    PREVIEW_LABEL,
    SIZE_NAMES,
    SUMMARY,
    Controller,
    eligible_phones,
    geometry,
    normalise,
    preview_geometry,
    selection,
    status_text,
    _validated_paths,
)


def _id(value):
    return base64.urlsafe_b64encode(bytes([value]) * 16).decode("ascii").rstrip("=")


class PhoneZonePolicyTests(unittest.TestCase):
    def setUp(self):
        self.displays = [
            {"id": "primary", "name": "Main", "rect": (0, 0, 1600, 900), "primary": True},
            {"id": "qt:secondary", "name": "Side", "rect": (-1920, 100, 1920, 1080), "primary": False},
        ]
        self.phone = {
            "id": _id(1), "name": "Pocket", "platform": "ios", "port": 0,
            "connected": True, "caps": ["files_v1", "files_v2"],
        }
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.path = Path(self.temp.name) / "report.txt"
        self.path.write_text("example", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_normalise_discards_invalid_values_and_uses_local_defaults(self):
        self.assertEqual(
            normalise({"enabled": 1, "screen_id": "", "position": [], "size": {}, "other": 1}),
            {"enabled": False, "screen_id": "primary", "position": "right", "size": "standard"},
        )

    def test_geometry_places_standard_target_inside_selected_display(self):
        self.assertEqual(
            geometry({"screen_id": "qt:secondary", "position": "right"}, self.displays),
            (-216, 604, 192, 72),
        )

    def test_geometry_places_corner_and_uses_requested_footprint(self):
        self.assertEqual(
            geometry({"screen_id": "primary", "position": "bottom_left", "size": "small"}, self.displays),
            (24, 820, 144, 56),
        )

    def test_geometry_shrinks_target_only_when_work_area_is_too_small(self):
        tiny = [{"id": "primary", "name": "Tiny", "rect": (0, 0, 10, 5), "primary": True}]
        self.assertEqual(geometry({"position": "bottom_right"}, tiny), (0, 0, 10, 5))

    def test_extra_large_target_retains_size_and_stays_inside_offset_displays(self):
        saved = {"screen_id": "qt:secondary", "size": "xlarge", "position": "bottom_right"}
        self.assertEqual(normalise(saved)["size"], "xlarge")
        self.assertFalse(normalise(saved)["enabled"])
        self.assertEqual(geometry(saved, self.displays), (-504, 964, 480, 192))
        self.assertEqual(geometry({"size": "large"}, self.displays)[2:], (320, 128))
        small = [{"id": "primary", "rect": (-200, -100, 300, 150), "primary": True}]
        self.assertEqual(geometry({"size": "xlarge"}, small), (-200, -100, 300, 150))

    def test_missing_or_ambiguous_screen_uses_primary_without_rebinding_saved_id(self):
        missing, fallback = selection({"screen_id": "mac:gone"}, self.displays)
        self.assertIs(missing, self.displays[0])
        self.assertTrue(fallback)
        duplicate = self.displays + [dict(self.displays[1])]
        chosen, fallback = selection({"screen_id": "qt:secondary"}, duplicate)
        self.assertIs(chosen, self.displays[0])
        self.assertTrue(fallback)
        self.assertEqual(normalise({"screen_id": "mac:gone"})["screen_id"], "mac:gone")

    def test_saved_hardware_identity_matches_even_when_display_id_is_primary(self):
        display = {"id": "primary", "hardware_id": "qt:stable", "rect": (0, 0, 800, 600), "primary": True}
        selected, fallback = selection({"screen_id": "qt:stable"}, [display])
        self.assertIs(selected, display)
        self.assertFalse(fallback)

    def test_eligible_phones_keeps_offline_and_marks_capability_state(self):
        offline = dict(self.phone, id=_id(2), connected=False)
        old_connected = dict(self.phone, id=_id(3), platform="android", caps=[])
        desktop = dict(self.phone, id=_id(4), port=24820)
        other = dict(self.phone, id=_id(5), platform="linux")
        rows = eligible_phones([self.phone, offline, old_connected, desktop, other])
        self.assertEqual([row["id"] for row in rows], [self.phone["id"], offline["id"], old_connected["id"]])
        self.assertEqual([(row["state"], row["eligible"]) for row in rows], [
            ("Connected", True), ("Offline", False), ("Unavailable", False),
        ])

    def test_eligible_phones_excludes_invalid_unpaired_or_unused_identities(self):
        missing_id = dict(self.phone)
        missing_id.pop("id")
        invalid_id = dict(self.phone, id="not-a-machine-id")
        dormant = dict(self.phone, id=_id(2), in_use=False)
        unpaired = dict(self.phone, id=_id(3), paired=False)
        self.assertEqual(eligible_phones([missing_id, invalid_id, dormant, unpaired]), [])

    def test_eligible_rows_do_not_copy_pairing_tokens_into_the_ui_model(self):
        row = eligible_phones([dict(self.phone, token="pairing-secret")])[0]
        self.assertNotIn("token", row)

    def test_drag_enter_never_offers_and_drag_leave_clears_candidate(self):
        offers = []
        controller = Controller(lambda peer_id, paths: offers.append((peer_id, paths)) or "transfer-1", [self.phone])
        entered = controller.enter([self.path])
        self.assertEqual(entered["state"], "candidate")
        self.assertEqual(offers, [])
        left = controller.leave()
        self.assertEqual(left["state"], "idle")
        self.assertEqual(controller.paths, ())
        self.assertEqual(controller.drop([self.path])["state"], "refused")
        self.assertEqual(offers, [])

    def test_drop_rechecks_file_and_offers_only_connected_capable_phone(self):
        offers = []
        controller = Controller(lambda peer_id, paths: offers.append((peer_id, paths)) or "t1", [self.phone])
        controller.enter([self.path])
        result = controller.drop([self.path])
        self.assertEqual(result["state"], "sent")
        self.assertEqual(result["transfer_id"], "t1")
        self.assertEqual(offers, [(self.phone["id"], (self.path,))])

    def test_drop_uses_the_release_payload_instead_of_enter_paths(self):
        second_path = Path(self.temp.name) / "second.txt"
        second_path.write_text("second", encoding="utf-8")
        offers = []
        controller = Controller(lambda peer_id, paths: offers.append(paths) or "t1", [self.phone])
        controller.enter([self.path])
        controller.drop([second_path])
        self.assertEqual(offers, [(second_path,)])

    def test_unavailable_offer_callback_does_not_claim_a_transfer_started(self):
        controller = Controller(lambda *_: None, [self.phone])
        controller.enter([self.path])
        result = controller.drop([self.path])
        self.assertEqual(result["state"], "refused")
        self.assertNotIn("transfer_id", result)

    def test_single_phone_disconnect_between_enter_and_drop_names_that_phone(self):
        peers = [self.phone]
        controller = Controller(lambda *_: self.fail("offline phones must not be offered"), lambda: peers)
        controller.enter([self.path])
        peers[:] = [dict(self.phone, connected=False)]
        result = controller.drop([self.path])
        self.assertEqual(result["text"], "Open Beamer Pocket on Pocket, then drop the files again.")

    def test_single_phone_losing_file_capability_before_drop_explains_old_app(self):
        peers = [self.phone]
        controller = Controller(lambda *_: self.fail("unsupported phones must not be offered"), lambda: peers)
        controller.enter([self.path])
        peers[:] = [dict(self.phone, caps=[])]
        result = controller.drop([self.path])
        self.assertEqual(
            result["text"],
            "This version of Beamer Pocket cannot receive files. Check Files in the phone's settings.",
        )

    def test_drop_through_a_symlinked_folder_is_kept_as_its_resolved_path(self):
        real = Path(self.temp.name) / "real"
        real.mkdir()
        target = real / "a.txt"
        target.write_text("hi")
        (Path(self.temp.name) / "linked").symlink_to(real, target_is_directory=True)
        paths = _validated_paths([Path(self.temp.name) / "linked" / "a.txt"])
        self.assertEqual((target.resolve(),), paths)

    def test_drop_rejects_symlink_or_folder_as_a_whole(self):
        folder = Path(self.temp.name) / "folder"
        folder.mkdir()
        link = Path(self.temp.name) / "link.txt"
        link.symlink_to(self.path)
        controller = Controller(lambda *_: self.fail("invalid paths must not be offered"), [self.phone])
        for paths in ([self.path, folder], [link]):
            controller.enter([self.path])
            result = controller.drop(paths)
            self.assertEqual(result["state"], "refused")
            self.assertEqual(result["text"], "Send files, or zip folders first.")

    def test_drag_enter_rejects_a_folder_without_retaining_any_paths(self):
        folder = Path(self.temp.name) / "folder"
        folder.mkdir()
        controller = Controller(lambda *_: self.fail("folders must not be offered"), [self.phone])
        result = controller.enter([folder])
        self.assertEqual(result["state"], "refused")
        self.assertEqual(result["text"], "Send files, or zip folders first.")
        self.assertEqual(controller.paths, ())

    def test_multiple_phones_require_explicit_choice_and_keep_target_id(self):
        second = dict(self.phone, id=_id(2), name="Pocket", platform="android")
        peers = [self.phone, second]
        offers = []
        controller = Controller(lambda peer_id, paths: offers.append((peer_id, paths)) or "t2", peers)
        controller.enter([self.path])
        chosen = controller.drop([self.path])
        self.assertEqual(chosen["state"], "choose")
        self.assertEqual([row["id"] for row in chosen["peers"]], [self.phone["id"], second["id"]])
        self.assertEqual(offers, [])
        sent = controller.choose(second["id"])
        self.assertEqual(sent["state"], "sent")
        self.assertEqual(offers[0][0], second["id"])

    def test_disconnect_before_choose_refuses_without_redirecting(self):
        second = dict(self.phone, id=_id(2), name="Other")
        peers = [self.phone, second]
        offers = []
        controller = Controller(lambda peer_id, paths: offers.append(peer_id) or "t3", lambda: peers)
        controller.enter([self.path])
        controller.drop([self.path])
        peers[:] = [dict(self.phone, connected=False), second]
        result = controller.choose(self.phone["id"])
        self.assertEqual(result["state"], "refused")
        self.assertIn("Open Beamer Pocket on Pocket", result["text"])
        self.assertEqual(offers, [])

    def test_chooser_expires_and_second_drop_cancels_without_sending(self):
        second = dict(self.phone, id=_id(2), name="Other")
        now = [5.0]
        offers = []
        controller = Controller(
            lambda peer_id, paths: offers.append(peer_id) or "t4", [self.phone, second], clock=lambda: now[0]
        )
        controller.enter([self.path])
        controller.drop([self.path])
        now[0] = 35.1
        self.assertEqual(controller.tick()["state"], "idle")
        controller.enter([self.path])
        controller.drop([self.path])
        result = controller.drop([self.path])
        self.assertEqual(result["state"], "refused")
        self.assertEqual(offers, [])

    def test_refusal_reasons_for_no_phone_offline_and_no_file_capability(self):
        cases = [
            ([], "Pair a phone in Mobile"),
            ([dict(self.phone, connected=False)], "Open Beamer Pocket on a paired phone, then drop again"),
            ([dict(self.phone, caps=[])], "No connected phone can receive files. Check Files in Beamer Pocket's settings."),
        ]
        for peers, expected in cases:
            with self.subTest(peers=peers):
                controller = Controller(lambda *_: self.fail("ineligible phone must not be offered"), peers)
                entered = controller.enter([self.path])
                self.assertEqual(entered["state"], "refused")
                self.assertEqual(entered["text"], expected)

    def test_allowed_and_capacity_are_checked_again_at_send(self):
        gates = {"allowed": True, "capacity": True}
        offers = []
        controller = Controller(
            lambda peer_id, paths: offers.append(peer_id) or "t5", [self.phone],
            allowed=lambda: gates["allowed"], capacity=lambda: gates["capacity"],
        )
        controller.enter([self.path])
        gates["allowed"] = False
        self.assertEqual(controller.drop([self.path])["state"], "refused")
        self.assertEqual(offers, [])

        gates["allowed"] = True
        controller.enter([self.path])
        gates["capacity"] = False
        full = controller.drop([self.path])
        self.assertEqual(full["text"], "Four transfers are already active. Finish or cancel one, then try again.")
        self.assertEqual(offers, [])

    def test_disallowed_or_full_zone_never_retains_a_drag_candidate(self):
        for option, text in (
            ("allowed", "Files cannot be sent while input is in use. Drop the files again."),
            ("capacity", "Four transfers are already active. Finish or cancel one, then try again."),
        ):
            with self.subTest(option=option):
                gates = {"allowed": True, "capacity": True}
                gates[option] = False
                controller = Controller(
                    lambda *_: self.fail("a disallowed drag must not be offered"), [self.phone],
                    allowed=lambda: gates["allowed"], capacity=lambda: gates["capacity"],
                )
                result = controller.enter([self.path])
                self.assertEqual(result["state"], "refused")
                self.assertEqual(result["text"], text)
                self.assertEqual(controller.paths, ())

    def test_status_text_uses_plain_words_and_omits_logical_units(self):
        self.assertEqual(
            SUMMARY,
            "Drag files onto a strip at the edge of your screen to send them to your phone.",
        )
        self.assertEqual(PREVIEW_LABEL, "Where the strip sits on your screen")
        self.assertEqual(
            SIZE_NAMES,
            {"small": "Small", "standard": "Standard", "large": "Large", "xlarge": "Extra large"},
        )
        self.assertEqual(
            POSITION_NAMES,
            {
                "left": "Left centre",
                "right": "Right centre",
                "top": "Top centre",
                "bottom": "Bottom centre",
                "top_left": "Top left",
                "top_right": "Top right",
                "bottom_left": "Bottom left",
                "bottom_right": "Bottom right",
            },
        )
        root = Path(__file__).resolve().parents[2]
        for rel in ("mac_app/mobile_page.py", "win_app/mobile_page.py"):
            source = (root / rel).read_text(encoding="utf-8")
            self.assertIn("phone_zone.POSITION_NAMES", source)
            self.assertIn("Screen unavailable — using primary", source)
            self.assertIn("phone_zone.status_text(", source)
            self.assertIn("phone_zone.preview_geometry(", source)
        text = status_text(
            {"enabled": True, "screen_id": "primary", "position": "right", "size": "large"},
            self.displays,
        )
        self.assertEqual(text, "On · large strip, right centre of the primary screen")
        self.assertNotIn("logical units", text)
        self.assertNotIn("Changing size does not enable it", text)
        secondary = status_text(
            {"enabled": False, "screen_id": "qt:secondary", "position": "top_left", "size": "xlarge"},
            self.displays,
        )
        self.assertEqual(secondary, "Off · extra large strip, top left of Side")

    def test_preview_geometry_matches_chosen_screen_aspect_ratio_and_strip_placement(self):
        displays = [
            {"id": "primary", "name": "Main", "rect": (0, 0, 1440, 900), "primary": True},
            {"id": "wide", "name": "Ultrawide", "rect": (0, 0, 3440, 1440), "primary": False},
            {"id": "portrait", "name": "Portrait", "rect": (0, 0, 1080, 1920), "primary": False},
        ]
        bounds = (0, 0, 260, 82)
        for screen_id, ratio in (("primary", 1440 / 900), ("wide", 3440 / 1440), ("portrait", 1080 / 1920)):
            screen_rect, zone_rect = preview_geometry(
                {"screen_id": screen_id, "position": "right", "size": "large"},
                displays,
                bounds,
            )
            sx, sy, sw, sh = screen_rect
            zx, zy, zw, zh = zone_rect
            self.assertAlmostEqual(sw / sh, ratio, places=4)
            self.assertGreaterEqual(zx, sx)
            self.assertLessEqual(zx + zw, sx + sw + 1e-6)
            self.assertGreater(zx, sx + sw / 2)
            self.assertAlmostEqual(zy + zh / 2, sy + sh / 2, places=4)

        screen_rect, top_left_zone = preview_geometry(
            {"screen_id": "primary", "position": "top_left", "size": "small"},
            displays,
            bounds,
        )
        sx, sy, sw, sh = screen_rect
        zx, zy, zw, zh = top_left_zone
        self.assertLess(zx + zw / 2, sx + sw / 2)
        self.assertLess(zy + zh / 2, sy + sh / 2)
    def test_specific_block_reason_from_allowed_callback_is_preserved(self):
        reason = ["Files cannot be sent while a full-screen app is in front."]
        controller = Controller(
            lambda *_: self.fail("a disallowed drag must not be offered"), [self.phone],
            allowed=lambda *, explain=False: reason[0] if explain else False,
        )
        result = controller.enter([self.path])
        self.assertEqual(result["state"], "refused")
        self.assertEqual(result["text"], "Files cannot be sent while a full-screen app is in front.")
        reason[0] = "Files cannot be sent while you are controlling DESK-WIN11."
        result = controller.enter([self.path])
        self.assertEqual(result["state"], "refused")
        self.assertEqual(result["text"], "Files cannot be sent while you are controlling DESK-WIN11.")


if __name__ == "__main__":
    unittest.main()
