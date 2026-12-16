"""What the windows do to the peers list, and the words they use for pairing, the same on every desktop."""

import ast
import copy
from pathlib import Path
from types import SimpleNamespace
import time
import unittest
from unittest import mock

from core import feature_flags, pairing, peerlist, protocol, receiver, ways

A = "AAAAAAAAAAAAAAAAAAAAAA"
B = "BBBBBBBBBBBBBBBBBBBBBw"
C = "CCCCCCCCCCCCCCCCCCCCCg"


def peer(ident, name="STUDIO-PC", token=None, **extra):
    return {"id": ident, "name": name, "platform": "windows", "token": token or ident * 3, "host": "192.0.2.12",
            "port": 24820, "send": True, "allow_drive": True, "side": "", "linked": True, "from_1_4": False,
            "paired_at": 1_700_000_000, **extra}


def settings(*peers, zones=()):
    return {"peers": [dict(entry) for entry in peers], "zones": [dict(zone) for zone in zones]}


class ComputerActions(unittest.TestCase):
    def test_retry_and_wake_only_the_selected_pairing(self):
        from core.tests import responder_harness
        entry = responder_harness.entry(responder_harness.C, "Laptop", hw="00:00:5e:00:53:01")
        link = mock.Mock(kind="timeout")
        link.live.return_value = False
        wake = mock.Mock(return_value=True)
        self.assertEqual(peerlist.try_connection(entry, link), "")
        link.redial_now.assert_called_once_with()
        self.assertEqual(peerlist.try_connection(entry, link, wake=wake), "")
        wake.assert_called_once_with(entry["id"])
        wake.reset_mock()
        for changed in (dict(hw=""), dict(in_use=False), dict(id=""), dict(from_1_4=True)):
            self.assertTrue(peerlist.try_connection(dict(entry, **changed), link, wake=wake))
        link.kind = "wrong_id"
        self.assertTrue(peerlist.try_connection(entry, link, wake=wake))
        wake.assert_not_called()
        self.assertIn("Input direction", peerlist.try_connection(dict(entry, send=False), link))
        self.assertTrue(peerlist.try_connection(entry, None))
        link.live.return_value = True
        self.assertTrue(peerlist.try_connection(entry, link))
        link.redial_now.assert_called_once_with()


class LabelTests(unittest.TestCase):
    def test_a_name_is_its_own_label_while_nothing_shares_it(self):
        labels = peerlist.labels([peer(A, "Desk"), peer(B, "Laptop")])
        self.assertEqual(labels, {A * 3: "Desk", B * 3: "Laptop"})

    def test_a_set_label_wins_but_an_empty_label_uses_the_machine_name(self):
        labelled = peer(A, "Discovered name", label="  Work Mac  ")
        cleared = peer(B, "This PC", label="  ")

        self.assertEqual(peerlist.labels([labelled, cleared]),
                         {labelled["token"]: "Work Mac", cleared["token"]: "This PC"})

    def test_a_label_is_trimmed_to_64_characters(self):
        entry = peer(A, "Machine", label="  " + "X" * 70 + "  ")

        self.assertEqual(peerlist.labels([entry])[entry["token"]], "X" * 64)

    def test_duplicate_labels_show_only_the_computer_name(self):
        first, second = peer(A, "First", label="Desk"), peer(B, "Second", label="Desk")

        self.assertEqual(peerlist.labels([first, second]),
                         {first["token"]: "Desk", second["token"]: "Desk"})

    def test_two_machines_with_one_name_each_do_not_show_their_ids(self):
        labels = peerlist.labels([peer(A, "Desk"), peer(B, "Desk"), peer(C, "Laptop")])
        self.assertEqual(labels[A * 3], "Desk")
        self.assertEqual(labels[B * 3], "Desk")
        self.assertEqual(labels[C * 3], "Laptop")

    def test_the_comparison_ignores_case_and_surrounding_space(self):
        labels = peerlist.labels([peer(A, "Desk"), peer(B, " desk ")])
        self.assertEqual(set(labels.values()), {"Desk", "desk"})

    def test_an_entry_with_no_id_yet_has_the_name_alone(self):
        labels = peerlist.labels([peer("", "Desk", token="legacy", from_1_4=True), peer(B, "Desk")])
        self.assertEqual(labels["legacy"], "Desk")
        self.assertEqual(labels[B * 3], "Desk")

    def test_an_entry_with_no_name_never_shows_its_address_or_id(self):
        labels = peerlist.labels([peer(A, ""), peer(B, "", host="")])
        self.assertEqual(labels[A * 3], "an unknown computer")
        self.assertEqual(labels[B * 3], "an unknown computer")

    def test_a_phone_without_a_token_is_not_labelled_as_a_machine(self):
        phone = {"id": "phone", "name": "Work phone", "port": 0}
        labels = peerlist.labels([peer(A, "Desk"), phone])
        self.assertEqual(labels, {A * 3: "Desk"})

    def test_a_paired_phone_keeps_its_label_for_input_sent_to_this_machine(self):
        phone = {"id": "phone", "name": "Phone", "port": 0, "token": "phone-token"}
        self.assertEqual(peerlist.labels([phone]), {"phone-token": "Phone"})


class FakeWelcomeLabelTests(unittest.TestCase):
    """The socket-free native fixture must teach the same peer metadata as a welcome."""

    def setUp(self):
        path = Path(__file__).resolve().parents[2] / "mac_app/tests/fake_link.py"
        tree = ast.parse(path.read_text())
        fixture = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "FakeLink")
        fixture.body = [node for node in fixture.body
                        if isinstance(node, ast.FunctionDef) and node.name in {"__init__", "up"}]
        constants = [node for node in tree.body if isinstance(node, ast.Assign)
                     and any(getattr(target, "id", None) in {"PEER_ID", "CAPS"} for target in node.targets)]
        namespace = {"copy": copy, "protocol": protocol}
        exec(compile(ast.Module(body=constants + [fixture], type_ignores=[]), str(path), "exec"), namespace)
        self.ident = bytes(range(1, 17))
        self.held = settings(peer("", "", token="paired-token", host="192.0.2.10", linked=False,
                                  send=False, allow_drive=False))

        def save(value):
            self.held.clear()
            self.held.update(value)

        self.book = receiver.PeerBook(lambda: self.held, save)
        self.link = namespace["FakeLink"]("paired-token", self.book, lambda: None)
        self.observed = []

        def observe(*_args):
            peers = self.book.read()
            self.observed.append((copy.deepcopy(peers[0]), peerlist.labels(peers)["paired-token"]))

        self.controller = SimpleNamespace(_link_state=observe, _link_up=observe)

    def test_welcome_name_is_available_to_both_callbacks_instead_of_the_address(self):
        self.link.up(self.controller, ident=self.ident, name="Office PC", platform="windows", hw="00:00:5e:00:53:02")

        self.assertEqual(len(self.observed), 2)
        for entry, label in self.observed:
            self.assertEqual(label, "Office PC")
            self.assertEqual((entry["id"], entry["name"], entry["platform"], entry["hw"], entry["linked"]),
                             (protocol.id_text(self.ident), "Office PC", "windows", "00:00:5e:00:53:02", True))
            self.assertEqual((entry["host"], entry["send"], entry["allow_drive"]),
                             ("192.0.2.10", False, False))

    def test_reconnecting_refreshes_metadata_and_keeps_the_local_label_and_hardware(self):
        self.held["peers"][0].update(id=protocol.id_text(self.ident), name="Old PC", label="My desk", hw="00:00:5e:00:53:02")
        self.link.up(self.controller, ident=self.ident, name="Renamed PC", platform="linux")

        self.assertEqual(len(self.observed), 2)
        for entry, label in self.observed:
            self.assertEqual(label, "My desk")
            self.assertEqual((entry["id"], entry["name"], entry["platform"], entry["hw"], entry["linked"]),
                             (protocol.id_text(self.ident), "Renamed PC", "linux", "00:00:5e:00:53:02", True))
            self.assertEqual((entry["send"], entry["allow_drive"]), (False, False))

    def test_a_missing_pairing_does_not_become_a_live_link(self):
        self.held["peers"].clear()
        with self.assertRaises(StopIteration):
            self.link.up(self.controller)
        self.assertFalse(self.link._live)
        self.assertEqual(self.observed, [])
        self.assertEqual(self.book.read(), [])


class PairedIdsTests(unittest.TestCase):
    def test_lists_only_live_desktops_and_excludes_the_receiver(self):
        desktop = protocol.id_text(bytes([1]) * 16)
        phone = protocol.id_text(bytes([2]) * 16)
        dormant = protocol.id_text(bytes([3]) * 16)
        receiver = protocol.id_text(bytes([4]) * 16)
        peers = [
            {"id": desktop, "port": 24820},
            {"id": phone, "port": 0},
            {"id": dormant, "port": 24820, "dormant": True, "dormant_reason": "forgotten"},
            {"id": receiver, "port": 24820},
        ]

        self.assertEqual(peerlist.paired_ids(peers, exclude=receiver), [desktop])


class AddPeerTests(unittest.TestCase):
    def test_a_new_entry_goes_on_the_end(self):
        held = settings(peer(A))
        peerlist.add_peer(held, peer(B))
        self.assertEqual([entry["id"] for entry in held["peers"]], [A, B])

    def test_a_replaced_entry_gives_its_place_to_the_new_one(self):
        # The first entry is the one the flat settings read, so the new one must not slip behind.
        held = settings(peer("", "Old", token="legacy", from_1_4=True), peer(B))
        peerlist.add_peer(held, peer(A, "New"), replaced=copy.deepcopy(held["peers"][0]))
        self.assertEqual([entry["id"] for entry in held["peers"]], [A, B])

    def test_a_machine_paired_crosses_by_its_whole_edge_until_its_ways_are_chosen(self):
        # Pairing made no zones before beta.5, so a second machine's side, once set, led nowhere
        # while the PC and laptop could still reach each other.
        held = settings(peer(A, side="left"), zones=[{"peer": A, "kind": "edge"}])
        peerlist.add_peer(held, peer(B, token="second"))
        self.assertEqual(held["zones"], [{"peer": A, "kind": "edge", "side": "left",
                                         "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0]},
                                         {"peer": B, "kind": "edge", "side": "bottom",
                                          "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0]}])
        self.assertEqual(ways.ways(held, B)["methods"], ["edge"])
        self.assertEqual(ways.ways(held, B)["parts"], list(ways.PARTS))

    def test_the_replaced_entrys_zones_go_with_it_when_it_was_matched_by_name_alone(self):
        held = settings(peer("", token="legacy", host="192.0.2.19", from_1_4=True), zones=[{"peer": "", "kind": "edge"}])
        peerlist.add_peer(held, peer(A), replaced=copy.deepcopy(held["peers"][0]))
        self.assertEqual(held["zones"], [{"peer": A, "kind": "edge", "side": "bottom",
                                         "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0]}])
        self.assertEqual(ways.ways(held, A)["methods"], ["edge"])

    def test_the_machine_at_the_1_4_entrys_host_takes_over_its_side_and_zones(self):
        # Every 1.4.x upgrader pairs again (no token migrates), and the user is at the screen
        # pairing that machine on purpose: its arrangement is not theirs to set a second time.
        old = peer("", token="legacy", from_1_4=True, linked=False, side="left", side_set_at=1_790_000_000,
                   side_by=C, paired_at=0)
        held = settings(old, zones=[{"peer": "", "kind": "edge"}, {"peer": "", "kind": "corner", "corner": "top_left",
                                                                    "edge": "left", "off": True}])
        peerlist.add_peer(held, peer(A, token="fresh"), replaced=copy.deepcopy(old))
        self.assertEqual(held["zones"], [{"peer": A, "kind": "edge", "side": "left",
                                         "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0]}])
        self.assertEqual(ways.ways(held, A)["methods"], ["edge"])
        entry = held["peers"][0]
        self.assertEqual((entry["side"], entry["side_set_at"], entry["side_by"]), ("left", 1_790_000_000, C))
        self.assertEqual(entry["token"], "fresh")

    def test_a_machine_at_that_host_of_another_platform_uses_its_derived_side(self):
        old = peer("", token="legacy", platform="macos", from_1_4=True, side="left")
        held = settings(old, zones=[{"peer": "", "kind": "edge"}])
        peerlist.add_peer(held, peer(A, token="fresh"), replaced=copy.deepcopy(old))
        self.assertEqual(held["zones"], [{"peer": A, "kind": "edge", "side": "bottom",
                                         "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0]}])
        self.assertEqual(ways.ways(held, A)["methods"], ["edge"])
        self.assertEqual(held["peers"][0]["side"], "bottom")

    def test_an_entry_that_is_not_the_1_4_one_gives_nothing_by_host(self):
        old = peer(B, token="legacy", linked=False, side="left")
        held = settings(old, zones=[{"peer": B, "kind": "edge"}])
        peerlist.add_peer(held, peer(A, token="fresh"), replaced=copy.deepcopy(old))
        self.assertEqual(held["zones"], [{"peer": A, "kind": "edge", "side": "bottom",
                                         "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0]}])
        self.assertEqual(ways.ways(held, A)["methods"], ["edge"])

    def test_zones_of_a_machine_paired_again_under_its_own_id_stay(self):
        held = settings(peer(A, linked=False), zones=[{"peer": A, "kind": "edge"}])
        peerlist.add_peer(held, peer(A, token="fresh"), replaced=copy.deepcopy(held["peers"][0]))
        self.assertEqual(held["zones"], [{"peer": A, "kind": "edge", "side": "bottom",
                                         "contact_span": [0.0, 1.0], "target_span": [0.0, 1.0]}])
        self.assertEqual(ways.ways(held, A)["methods"], ["edge"])
        self.assertEqual(held["peers"][0]["token"], "fresh")

    def test_other_machines_zones_are_left_alone(self):
        held = settings(peer(A), peer("", token="legacy", from_1_4=True), zones=[{"peer": A, "kind": "edge"}])
        peerlist.add_peer(held, peer(B), replaced=copy.deepcopy(held["peers"][1]))
        self.assertEqual(held["zones"], [
            {"peer": A, "kind": "part", "parts": ["start"], "side": "bottom",
             "contact_span": [0.0, 0.5], "target_span": [0.5, 1.0]},
            {"peer": B, "kind": "part", "parts": ["middle", "end"], "side": "bottom",
             "contact_span": [0.5, 1.0], "target_span": [0.0, 0.5]},
        ])
        self.assertEqual(ways.ways(held, A)["methods"], ["edge"])
        self.assertEqual(ways.ways(held, B)["methods"], ["edge"])

    def test_an_entry_replaced_by_token_is_found_though_the_caller_holds_a_copy(self):
        held = settings(peer(A, token="one"))
        peerlist.add_peer(held, peer(B), replaced={**held["peers"][0]})
        self.assertEqual([entry["id"] for entry in held["peers"]], [B])


class RemovePeerTests(unittest.TestCase):
    def test_the_entry_and_its_zones_go(self):
        held = settings(peer(A), peer(B), zones=[{"peer": A, "kind": "edge"}, {"peer": B, "kind": "edge"}])
        held["layout"] = {A: {"x": 0, "y": 0, "w": 160, "h": 100},
                           B: {"x": 160, "y": 0, "w": 160, "h": 100}}
        removed = peerlist.remove_peer(held, A * 3)
        self.assertEqual(removed["id"], A)
        self.assertEqual([entry["id"] for entry in held["peers"]], [B])
        self.assertEqual(held["zones"], [{"peer": B, "kind": "edge"}])
        self.assertNotIn(A, held["layout"])

    def test_forgetting_the_peer_that_lists_a_third_party_prunes_its_tile(self):
        held = settings(peer(A, paired_with=[B]), peer(C))
        held["machine_id"] = C
        held["layout"] = {A: {"x": 160, "y": 0, "w": 160, "h": 100},
                           B: {"x": 320, "y": 0, "w": 160, "h": 100, "name": "Test box"},
                           C: {"x": 0, "y": 0, "w": 160, "h": 100}}

        peerlist.remove_peer(held, A * 3)

        self.assertNotIn(A, held["layout"])
        self.assertNotIn(B, held["layout"])

    def test_an_unknown_token_removes_nothing(self):
        held = settings(peer(A))
        self.assertIsNone(peerlist.remove_peer(held, "nope"))
        self.assertEqual(len(held["peers"]), 1)

    def test_the_entry_migrated_from_1_4_goes_with_the_zones_that_name_no_one(self):
        held = settings(peer("", token="legacy", from_1_4=True), zones=[{"peer": "", "kind": "edge"}])
        peerlist.remove_peer(held, "legacy")
        self.assertEqual((held["peers"], held["zones"]), ([], []))


class WordsTests(unittest.TestCase):
    def test_no_answer_explains_recovery_on_a_routed_network(self):
        text = peerlist.pairing_error_text(pairing.PairingError("no_answer"), "192.0.2.70")
        self.assertIn("192.0.2.70 could not be reached", text)
        self.assertIn("route", text)
        self.assertIn("firewall", text)
        self.assertIn("code", text)
        self.assertNotIn("Back", text)
        self.assertNotIn("same network", text)

    def test_network_help_covers_the_three_ip_paths_and_their_limits(self):
        for phones_enabled in (False, True):
            with self.subTest(phones_enabled=phones_enabled), \
                    mock.patch.object(feature_flags, "PHONE_FEATURES", phones_enabled):
                text = peerlist.network_pairing_help(24821, 24820)
                for phrase in ("Ethernet", "same subnet", "gateway", "VPN", "NAT", "static IP", "TCP", "UDP", "24821", "24820",
                               "without disabling them or exposing ports to the internet"):
                    self.assertIn(phrase, text)
                if phones_enabled:
                    self.assertIn("Phone hotspot", text)
                    self.assertIn("Client isolation on some hotspots blocks pairing", text)
                else:
                    self.assertNotIn("Phone", text)
                    self.assertNotIn("hotspot", text)

    def test_every_requester_error_has_a_sentence_naming_the_machine(self):
        for reason in (pairing.ERROR_NOT_PAIRING, pairing.ERROR_REFUSED, pairing.ERROR_VERSION, "no_answer"):
            text = peerlist.pairing_error_text(pairing.PairingError(reason), "Desk")
            self.assertIn("Desk", text, reason)
            self.assertTrue(text.endswith("."), reason)

    def test_mismatched_versions_do_not_guess_which_computer_is_older(self):
        text = peerlist.pairing_error_text(pairing.PairingError(pairing.ERROR_VERSION), "Desk")
        self.assertEqual(text, "Beamer on Desk uses a different version. Update Beamer on both computers to\u00a0pair.")
        self.assertEqual(peerlist.host_outcome_text("version", None),
                         "The two versions of Beamer cannot pair. Update Beamer on both computers.")

    def test_known_names_the_entry_and_the_day_it_was_paired(self):
        entry = peer(A, "Desk", paired_at=int(time.mktime((2026, 9, 24, 12, 0, 0, 0, 0, -1))))
        text = peerlist.pairing_error_text(pairing.AlreadyPaired(entry), "that machine")
        self.assertIn("Desk", text)
        self.assertIn("24-09-2026", text)
        self.assertIn("Remove", text)

    def test_known_without_a_day_for_an_entry_that_has_none(self):
        text = peerlist.pairing_error_text(pairing.AlreadyPaired(peer(A, "Desk", paired_at=0)), "that machine")
        self.assertNotIn("1970", text)
        self.assertIn("Desk", text)

    def test_known_where_the_other_machine_claimed_this_ones_own_id(self):
        text = peerlist.pairing_error_text(pairing.AlreadyPaired(None), "that machine")
        self.assertIn("this computer", text.lower())

    def test_full_may_be_either_machine_and_known_from_the_host_says_to_remove_this_one_there(self):
        full = peerlist.pairing_error_text(pairing.PairingError(pairing.ERROR_FULL), "Desk")
        self.assertIn("Either this computer or Desk", full)
        self.assertIn("Remove one", full)
        known = peerlist.pairing_error_text(pairing.PairingError(pairing.ERROR_KNOWN), "Desk")
        self.assertEqual(known, "Desk already has this computer paired. Remove this computer from its list there, then pair\u00a0again.")

    def test_not_saved_and_busy_say_what_to_do(self):
        self.assertIn("could not save", peerlist.pairing_error_text(pairing.PairingError("not_saved"), "Desk"))
        self.assertIn("moment", peerlist.pairing_error_text(pairing.PairingError("busy"), "Desk"))

    def test_unknown_failures_offer_recovery_without_printing_exception_details(self):
        self.assertEqual(peerlist.pairing_error_text(pairing.PairingError("strange"), "Desk"),
                         "Pairing with Desk did not finish. Show a fresh code there and try\u00a0again.")
        hidden = peerlist.pairing_error_text(pairing.PairingError("strange"), "Desk", hide=True)
        self.assertNotIn("Desk", hidden)
        self.assertNotIn("strange", hidden)
        self.assertIn("new code", peerlist.pairing_error_text(pairing.PairingError(pairing.ERROR_BAD_QR), "Desk"))

    def test_every_outcome_a_code_can_end_in_has_a_sentence(self):
        for outcome in ("paired", "refused", "version", "expired", "known", "known_there", "full", "not_saved"):
            text = peerlist.host_outcome_text(outcome, peer(A, "Desk"))
            self.assertTrue(text and text.endswith("."), outcome)

    def test_known_there_says_what_wire_md_says(self):
        self.assertIn("That computer may already be paired here, or the code was wrong.",
                      peerlist.host_outcome_text("known_there", None))

    def test_a_code_that_ended_without_an_outcome_says_nothing(self):
        self.assertEqual(peerlist.host_outcome_text(None, None), "")


class LabelForTests(unittest.TestCase):
    def test_finds_the_label_by_token_by_id_or_by_host(self):
        first, second = peer(A, "Studio"), peer(B, "studio")
        first.update(host="192.0.2.10")
        second.update(host="192.0.2.11")
        labels = peerlist.labels([first, second])
        self.assertEqual(peerlist.label_for([first, second], token=second["token"]), labels[second["token"]])
        self.assertEqual(peerlist.label_for([first, second], peer_id=first["id"]), labels[first["token"]])
        self.assertEqual(peerlist.label_for([first, second], host="192.0.2.11"), labels[second["token"]])
        self.assertEqual(peerlist.label_for([first, second], token=first["token"]), "Studio")

    def test_a_phone_without_a_token_has_no_machine_label(self):
        phone = {"id": "phone", "name": "Work phone", "port": 0}
        self.assertEqual(peerlist.label_for([peer(A, "Desk"), phone], peer_id="phone"), "")

    def test_a_known_desktop_name_does_not_require_a_pairing_token_to_be_displayed(self):
        desktop = {"id": "mac", "name": "Sams-MacBook-Pro", "port": 24820}

        self.assertEqual(peerlist.label_for([desktop], peer_id="mac"), "Sams-MacBook-Pro")

    def test_a_machine_nobody_knows_has_no_label(self):
        self.assertEqual(peerlist.label_for([peer(A, "Desk")], token="nope"), "")
        self.assertEqual(peerlist.label_for([], peer_id="nope"), "")


class SharingANameTests(unittest.TestCase):
    def test_names_are_compared_as_labels_compares_them(self):
        machines = [{"name": " Studio "}, {"name": "studio"}, {"name": "Other"}]
        self.assertEqual(peerlist.sharing_a_name(machines), [True, True, False])

    def test_a_lone_machine_shares_with_nobody(self):
        self.assertEqual(peerlist.sharing_a_name([{"name": "Studio"}]), [False])
        self.assertEqual(peerlist.sharing_a_name([]), [])


class RefusalTextTests(unittest.TestCase):
    """What a refused crossing says on either desktop, naming the machine in the way when the
    refusal's `other` named one this machine knows (WIRE.md section 5)."""

    def test_owned_and_busy_name_the_machine_in_the_way(self):
        self.assertEqual(peerlist.refusal_text("owned", "Laptop-PC", "Desk-PC"),
                         "Can't cross to Laptop-PC: it is being driven from Desk-PC.")
        self.assertEqual(peerlist.refusal_text("busy", "Desk-PC", "Laptop-PC"),
                         "Can't cross to Desk-PC: it is driving Laptop-PC.")

    def test_with_no_machine_named_it_is_another_machine(self):
        self.assertEqual(peerlist.refusal_text("owned", "Laptop-PC", ""),
                         "Can't cross to Laptop-PC: another computer is driving it.")
        self.assertEqual(peerlist.refusal_text("busy", "Desk-PC", None),
                         "Can't cross to Desk-PC: it is driving another computer.")

    def test_other_reasons_are_left_to_the_apps_own_words(self):
        for why in ("not_allowed", "sent_home", "malformed", "refused"):
            self.assertIsNone(peerlist.refusal_text(why, "Bee", "Sea"))

    def test_permissions_and_lost_links_name_the_peer_and_a_recovery_step(self):
        for why, step in (("accessibility", "Accessibility"), ("remote_desktop", "Remote Desktop"),
                          ("link_lost", "Check that Beamer is open"), ("no_answer", "try again"),
                          ("desktop_switch", "use the keyboard on Bee")):
            text = peerlist.refusal_text(why, "Bee", None)
            self.assertIn("Bee", text)
            self.assertIn(step, text)

    def test_a_repeated_refusal_notice_is_suppressed_during_the_same_push(self):
        throttle = peerlist.RefusalThrottle()
        message = peerlist.refusal_text("busy", "Desk-PC", "Laptop-PC")
        self.assertTrue(throttle.allow(message, 10.0))
        self.assertFalse(throttle.allow(message, 20.0))
        self.assertTrue(throttle.allow(message, 41.0))


class WrapPeerNameTests(unittest.TestCase):
    def test_short_name_stays_on_one_line_untouched(self):
        self.assertEqual(peerlist.wrap_peer_name("Gaming-PC", 20, len), "Gaming-PC")

    def test_thirty_character_name_wraps_at_word_or_bracket_boundary_without_truncating(self):
        name = "Studio MacBook Pro (14-inch)!!"
        self.assertEqual(len(name), 30)
        for width in (20, 28):
            with self.subTest(width=width):
                wrapped = peerlist.wrap_peer_name(name, width, len)
                self.assertEqual(wrapped, "Studio MacBook Pro \n(14-inch)!!")
                self.assertNotIn("…", wrapped)

    def test_space_at_a_line_break_does_not_count_against_the_width(self):
        # "Synthetic Editing" fills the width exactly; the space that ends the line is not drawn.
        wrapped = peerlist.wrap_peer_name("Synthetic Editing Computer", 17, len)
        self.assertEqual(wrapped, "Synthetic Editing \nComputer")

    def test_unspaced_bracket_boundary_wraps_onto_second_line_without_truncating(self):
        name = "StudioWorkstation(ABCD)"
        wrapped = peerlist.wrap_peer_name(name, 18, len)
        self.assertEqual(wrapped, "StudioWorkstation\n(ABCD)")

    def test_name_longer_than_two_lines_keeps_every_character(self):
        name = "Studio Primary Production MacBook Pro (16-inch, Late 2026, Studio Display)"
        wrapped = peerlist.wrap_peer_name(name, 26, len)
        lines = wrapped.split("\n")
        self.assertGreater(len(lines), 2)
        self.assertEqual("".join(lines), name)
        self.assertTrue(all(len(line.rstrip()) <= 26 for line in lines))

    def test_long_unbroken_name_uses_the_supplied_glyph_widths_without_loss(self):
        name = "WideWWNarrowiiii" * 8
        measure = lambda value: sum(3 if char == "W" else 1 for char in value)
        wrapped = peerlist.wrap_peer_name(name, 14, measure)
        self.assertEqual("".join(wrapped.splitlines()), name)
        self.assertTrue(all(measure(line) <= 14 for line in wrapped.splitlines()))

    def test_narrower_than_one_glyph_still_makes_progress_without_loss(self):
        self.assertEqual(peerlist.wrap_peer_name("WW", 1, lambda value: len(value) * 3), "W\nW")

    def test_spacing_and_unicode_are_retained(self):
        name = "Bureau  éclairé [制作室]  Machine"
        wrapped = peerlist.wrap_peer_name(name, 9, len)
        self.assertEqual(wrapped.replace("\n", ""), name)
        self.assertTrue(all(len(line) <= 9 for line in wrapped.splitlines()))


if __name__ == "__main__":
    unittest.main()
