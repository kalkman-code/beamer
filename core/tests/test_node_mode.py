"""Node authority never derives from ordinary pairing or preference timestamps."""

import base64
import copy
import unittest
import unittest.mock

from core import node_mode as node


def identity(byte):
    return base64.urlsafe_b64encode(bytes([byte]) * 16).decode().rstrip("=")


HERE, PARENT, OTHER = (identity(i) for i in (1, 2, 3))
CAP = node.CAPABILITY


def settings():
    return {
        "schema": 6, "machine_id": HERE, "peers": [
            {"id": PARENT, "token": "synthetic-pairing", "send": True,
             "allow_drive": True, "in_use": True, "platform": "mac"}],
        "zones": [], "layout": {}, "crossing": {
            "methods": ["shortcut"], "resistance_px": 120, "block_while_dragging": True,
            "shortcut_goes_to": "last", "media_policy": "local", "home_chord": "alt+shift+cmd+f12",
            "pause_chord": "",
            "glow_style": "glow", "glow_colour": "signal", "effect_length": "normal",
            "effect_size": "medium", "frame_rate": "display", "shortcut_arrival": True,
            "shortcut_arrival_style": "match", "surprise_style": False,
            "surprise_style_pool": "all", "surprise_styles": [], "surprise_colour": False,
            "surprise_size": False, "surprise_length": False,
        }, "trigger_key": "alt_r", "trigger_style": "double_tap", "double_tap_ms": 300,
        "same_on_both": True, "same_groups": ["design"], "design_follow_peer": OTHER,
        "clipboard_receive_enabled": True,
    }


def policy():
    return node.policy_from_settings(settings(), "mac", capabilities=[CAP])


def pending(**kwargs):
    return node.begin_enrolment(settings(), PARENT, 1, policy(), local_consent=True,
                                supported=[CAP], **kwargs)


def active():
    saved = pending()
    return node.acknowledge(saved, PARENT, node.acknowledgement(saved))


class NodeLifecycleTests(unittest.TestCase):
    def test_legacy_and_explicit_full_are_full(self):
        self.assertEqual(node.runtime_role(settings()), "full")
        self.assertEqual(node.load_record({"node_mode": node.FULL_RECORD}), node.FULL_RECORD)

    def test_role_checks_do_not_copy_and_loaded_records_stay_private(self):
        # Runtime checks must validate without copying; loaded records stay private.
        recovery = {"schema": 1, "role": "recovery", "reason": "synthetic"}
        for saved in (settings(), {**settings(), "node_mode": copy.deepcopy(node.FULL_RECORD)},
                      {**settings(), "node_mode": recovery}):
            with self.subTest(role=saved.get("node_mode", {}).get("role", "legacy")):
                with unittest.mock.patch.object(node.copy, "deepcopy", side_effect=AssertionError("copied")):
                    role = node.runtime_role(saved)
                    node.management_active(saved)
                self.assertEqual(role, saved.get("node_mode", node.FULL_RECORD)["role"])
                loaded = node.load_record(saved)
                loaded["role"] = "changed"
                self.assertEqual(node.FULL_RECORD, {"schema": 1, "role": "full"})
                self.assertEqual(node.runtime_role(saved), role)
        self.assertEqual(node.runtime_role({**settings(), "node_mode": {"schema": 1, "role": "node"}}), "recovery")

    def test_corrupt_or_future_role_never_falls_back_to_full(self):
        for record in (None, {}, {"role": "full", "schema": 2}, {"schema": 1, "role": "node"}):
            with self.subTest(record=record):
                saved = {"node_mode": record}
                self.assertEqual(node.runtime_role(saved), "recovery")
                self.assertTrue(node.management_active(saved))
                with self.assertRaises(node.RecoveryRequired):
                    node.require_full(saved)

    def test_pairing_without_local_management_consent_does_not_enrol(self):
        with self.assertRaises(node.PolicyRejected):
            node.begin_enrolment(settings(), PARENT, 1, policy(), local_consent=False,
                                  supported=[CAP])
        self.assertEqual(node.runtime_role(settings()), "full")

    def test_pending_is_paused_until_exact_parent_acknowledgement(self):
        saved = pending()
        self.assertEqual(node.runtime_role(saved), "node")
        self.assertEqual(node.load_record(saved)["status"], "pending")
        self.assertTrue(node.load_record(saved)["paused"])
        for field, value in (("generation", 2), ("revision", 2), ("digest", "wrong"), ("node_id", OTHER)):
            ack = node.acknowledgement(saved)
            ack[field] = value
            with self.subTest(field=field), self.assertRaises(node.PolicyRejected):
                node.acknowledge(saved, PARENT, ack)
        with self.assertRaises(node.PolicyRejected):
            node.acknowledge(saved, OTHER, node.acknowledgement(saved))
        joined = node.acknowledge(saved, PARENT, node.acknowledgement(saved))
        self.assertEqual(node.load_record(joined)["status"], "active")
        self.assertFalse(node.load_record(joined)["paused"])

    def test_self_second_parent_chains_and_cycles_are_rejected(self):
        attempts = [dict(parent_id=HERE), dict(parent_role="node"),
                    dict(parent_children=[HERE]), dict(node_has_children=True)]
        for changes in attempts:
            with self.subTest(changes=changes), self.assertRaises(node.PolicyRejected):
                args = dict(parent_id=PARENT, parent_role="full", parent_children=[], node_has_children=False)
                args.update(changes)
                node.begin_enrolment(settings(), generation=1, policy=policy(), local_consent=True,
                                      supported=[CAP], **args)
        with self.assertRaises(node.PolicyRejected):
            node.begin_enrolment(active(), OTHER, 2, policy(), local_consent=True, supported=[CAP])

    def test_unsupported_or_partial_policy_is_refused_as_a_whole(self):
        for changed in ({"capabilities": ["unavailable"]}, {"values": {}},
                        {"values": {**policy()["values"], "auth_token": "forbidden"}}):
            proposed = {**policy(), **changed}
            with self.subTest(changed=changed), self.assertRaises(node.PolicyRejected):
                node.begin_enrolment(settings(), PARENT, 1, proposed, local_consent=True,
                                      supported=[CAP])

    def test_new_revision_binds_authenticated_peer_membership_and_local_facts(self):
        record = node.load_record(active())
        envelope = node.policy_envelope(record, policy(), 2)
        before = copy.deepcopy(record)
        for peer, changed in ((OTHER, {}), (PARENT, {"generation": 2}),
                              (PARENT, {"revision": 1}), (PARENT, {"revision": True})):
            with self.subTest(peer=peer, changed=changed), self.assertRaises(node.PolicyRejected):
                node.accept_policy(record, {**envelope, **changed}, [CAP], authenticated_peer=peer)
        newer = node.accept_policy(record, envelope, [CAP], authenticated_peer=PARENT)
        self.assertEqual(newer["revision"], 2)
        self.assertEqual(record, before)

    def test_local_permission_or_display_loss_keeps_last_revision(self):
        joined = active()
        record = node.load_record(joined)
        proposed = {**policy(), "permissions": ["input"], "displays": ["display-1", "display-2"]}
        envelope = node.policy_envelope(record, proposed, 2)
        for permissions, displays in (([], ["display-1", "display-2"]), (["input"], ["display-1"])):
            with self.subTest(permissions=permissions, displays=displays), self.assertRaises(node.PolicyRejected):
                node.apply_policy(joined, PARENT, envelope, [CAP], permissions=permissions,
                                  displays=displays)
        self.assertEqual(node.load_record(joined)["revision"], 1)

    def test_parent_cannot_clear_local_pause_and_emergency_release_is_durable(self):
        paused = node.emergency_release(active())
        self.assertTrue(node.load_record(paused)["paused"])
        record = node.load_record(paused)
        with self.assertRaises(node.PolicyRejected):
            node.accept_policy(record, node.policy_envelope(record, policy(), 2), [CAP],
                               authenticated_peer=PARENT)
        self.assertFalse(node.load_record(node.set_paused(paused, False))["paused"])

    def test_leave_offline_revokes_generation_before_restoring_preferences(self):
        joined = active()
        joined["crossing"]["resistance_px"] = 200
        left = node.leave(joined, choice="restore")
        self.assertEqual(node.runtime_role(left), "full")
        self.assertEqual(left["node_revocations"][PARENT], 1)
        self.assertEqual(left["crossing"]["resistance_px"], 120)
        self.assertEqual(left["peers"][0]["token"], "synthetic-pairing")
        self.assertFalse(left["peers"][0]["allow_drive"])
        self.assertFalse(left["same_on_both"])
        self.assertEqual(left["design_follow_peer"], "")
        with self.assertRaises(node.PolicyRejected):
            node.begin_enrolment(left, PARENT, 1, policy(), local_consent=True, supported=[CAP])

    def test_restore_cannot_resurrect_revoked_permission_or_pairing(self):
        joined = node.revoke_permissions(active(), ["input"])
        joined["peers"][0]["token"] = "replacement-pairing"
        left = node.leave(joined, choice="restore")
        self.assertEqual(left["node_revoked_permissions"], ["input"])
        self.assertEqual(left["peers"][0]["token"], "replacement-pairing")
        self.assertNotIn("peers", node.load_record(active())["snapshot"])

    def test_corrupt_restore_revokes_first_and_explicit_safe_recovery_is_offline(self):
        joined = active()
        joined["node_mode"]["snapshot"] = None
        left = node.leave(joined, choice="restore")
        self.assertEqual(node.runtime_role(left), "recovery")
        self.assertEqual(left["node_revocations"][PARENT], 1)
        recovered = node.recover_full(left, local_consent=True)
        self.assertEqual(node.runtime_role(recovered), "full")
        self.assertEqual(recovered["peers"], [])
        self.assertEqual(recovered["zones"], [])
        with self.assertRaises(node.PolicyRejected):
            node.recover_full(left, local_consent=False)

    def test_legacy_writers_cannot_drop_authority_or_change_managed_values(self):
        joined = active()
        for change in (lambda s: s.pop("node_mode"),
                       lambda s: s["crossing"].update(resistance_px=500),
                       lambda s: s.update(same_on_both=True)):
            altered = copy.deepcopy(joined)
            change(altered)
            with self.subTest(altered=altered), self.assertRaises(node.PolicyRejected):
                node.ensure_writable(joined, altered)
        local = copy.deepcopy(joined)
        local["appearance"] = "dark"
        local["peers"][0]["host"] = "synthetic.invalid"
        node.ensure_writable(joined, local)

    def test_parent_enrolment_suspends_mesh_and_waits_for_node_ack(self):
        parent = settings()
        parent["machine_id"] = PARENT
        parent["peers"][0]["id"] = HERE
        staged = node.begin_parent(parent, HERE, 1, policy(), local_consent=True,
                                   supported=[CAP])
        self.assertTrue(node.management_active(staged))
        self.assertEqual(node.runtime_role(staged), "full")
        self.assertFalse(staged["same_on_both"])
        ack = node.acknowledgement(pending())
        approved = node.acknowledge_parent(staged, HERE, ack)
        self.assertEqual(approved["node_children"][HERE]["status"], "active")
        released = node.release_child(approved, HERE)
        self.assertEqual(released["node_children"], {})
        self.assertFalse(released["same_on_both"])

    def test_targets_need_existing_local_pairing_and_cannot_create_grants(self):
        target = {"peer": OTHER, "display": "display-1", "side": "right", "methods": ["edge"],
                  "parts": ["start", "middle", "end"], "corner": "top_right"}
        proposed = {**policy(), "targets": [target]}
        with self.assertRaises(node.PolicyRejected):
            node.begin_enrolment(settings(), PARENT, 1, proposed, local_consent=True,
                                  supported=[CAP], displays=["display-1"])
        target["peer"] = PARENT
        local = settings()
        local["peers"][0]["send"] = False
        with self.assertRaises(node.PolicyRejected):
            node.begin_enrolment(local, PARENT, 1, proposed, local_consent=True,
                                  supported=[CAP], displays=["display-1"])

    def test_compiled_target_is_scoped_to_one_of_multiple_physical_displays(self):
        local = settings()
        local["peers"][0].update(port=24820, side="right")
        local["layout"] = {
            HERE: {"x": 0, "y": 0, "w": 160, "h": 100, "displays": {
                "display-1": {"x": 0, "y": 0, "w": 1920, "h": 1080},
                "display-2": {"x": 1920, "y": 0, "w": 1920, "h": 1080}}},
            PARENT: {"x": 160, "y": 0, "w": 80, "h": 100},
        }
        target = {"peer": PARENT, "display": "display-2", "side": "right", "methods": ["edge"],
                  "parts": ["start", "middle", "end"], "corner": "top_right"}
        proposed = {**policy(), "targets": [target], "displays": ["display-1", "display-2"],
                    "permissions": ["input"]}
        staged = node.begin_enrolment(local, PARENT, 1, proposed, local_consent=True,
                                      supported=[CAP], displays=["display-1", "display-2"], permissions=["input"])
        joined = node.acknowledge(staged, PARENT, node.acknowledgement(staged), platform="mac",
                                  displays=["display-1", "display-2"], permissions=["input"])
        self.assertEqual({zone["display"] for zone in joined["zones"]}, {"display-2"})
        self.assertEqual({zone["peer"] for zone in joined["zones"]}, {PARENT})
        self.assertEqual(joined["peers"][0]["token"], local["peers"][0]["token"])
        proposed["targets"][0]["display"] = "display-1"
        envelope = node.policy_envelope(node.load_record(joined), proposed, 2)
        with self.assertRaises(node.PolicyRejected):
            node.apply_policy(joined, PARENT, envelope, [CAP], platform="mac", permissions=["input"],
                              displays=["display-1", "display-2"])
        self.assertEqual(node.load_record(joined)["revision"], 1)

    def test_generic_peer_write_cannot_escalate_local_control(self):
        joined = active()
        joined["peers"][0]["allow_drive"] = False
        escalated = copy.deepcopy(joined)
        escalated["peers"][0]["allow_drive"] = True
        with self.assertRaises(node.PolicyRejected):
            node.ensure_writable(joined, escalated)

    def test_corrupt_snapshot_value_leaves_revoked_recovery(self):
        joined = active()
        joined["node_mode"]["snapshot"]["crossing"]["resistance_px"] = "corrupt"
        left = node.leave(joined, "restore")
        self.assertEqual(node.runtime_role(left), "recovery")
        self.assertEqual(left["node_revocations"][PARENT], 1)

    def test_safe_recovery_from_fully_corrupt_state_has_valid_new_identity(self):
        recovered = node.recover_full({"node_mode": None, "machine_id": "broken"}, local_consent=True)
        self.assertEqual(node.runtime_role(recovered), "full")
        self.assertTrue(node._machine_id(recovered["machine_id"]))
        self.assertEqual(recovered["schema"], 6)
        self.assertFalse(recovered["shortcut"])
        self.assertEqual(recovered["peers"], [])

    def test_releasing_one_child_never_revokes_another_child(self):
        parent = settings()
        parent["machine_id"] = PARENT
        parent["peers"] = [{"id": child, "token": "synthetic-pairing"} for child in (HERE, OTHER)]
        first = node.begin_parent(parent, HERE, 1, policy(), local_consent=True, supported=[CAP])
        second = node.begin_parent(first, OTHER, 1, policy(), local_consent=True, supported=[CAP])
        released = node.release_child(second, HERE)
        self.assertEqual(node.runtime_role(released), "full")
        self.assertIn(OTHER, released["node_children"])
        with self.assertRaises(node.PolicyRejected):
            node.begin_parent(released, HERE, 1, policy(), local_consent=True, supported=[CAP])

    def test_parent_desired_revision_stays_separate_until_exact_node_ack(self):
        parent = settings()
        parent["machine_id"] = PARENT
        parent["peers"][0]["id"] = HERE
        enrolled = node.begin_parent(parent, HERE, 1, policy(), local_consent=True, supported=[CAP])
        enrolled = node.acknowledge_parent(enrolled, HERE, node.acknowledgement(pending()))
        updated = policy()
        updated["values"]["resistance_px"] = 200
        desired = node.propose_policy(enrolled, HERE, updated, 2, local_consent=True, supported=[CAP])
        self.assertEqual(desired["node_children"][HERE]["revision"], 1)
        self.assertEqual(desired["node_children"][HERE]["policy"]["values"]["resistance_px"], 120)
        self.assertEqual(node.desired_envelope(desired, HERE)["revision"], 2)
        ack = {key: value for key, value in node.desired_envelope(desired, HERE).items() if key != "policy"}
        for peer, changed in ((OTHER, {}), (HERE, {"digest": "wrong"}), (HERE, {"revision": 1})):
            with self.subTest(peer=peer, changed=changed), self.assertRaises(node.PolicyRejected):
                node.acknowledge_parent(desired, peer, {**ack, **changed})
        acknowledged = node.acknowledge_parent(desired, HERE, ack)
        self.assertEqual(acknowledged["node_children"][HERE]["revision"], 2)
        self.assertEqual(acknowledged["node_children"][HERE]["policy"]["values"]["resistance_px"], 200)
        self.assertEqual(acknowledged["node_proposals"], {})
        for revision in (True, 1, 2, 2 ** 53):
            with self.subTest(revision=revision), self.assertRaises(node.PolicyRejected):
                node.propose_policy(acknowledged, HERE, updated, revision, local_consent=True, supported=[CAP])

    def test_phone_pairing_never_grants_desktop_management(self):
        for values in ({"port": 0}, {"platform": "ios"}, {"platform": "android"}):
            local = settings()
            local["peers"][0].update(values)
            with self.subTest(values=values), self.assertRaises(node.PolicyRejected):
                node.begin_enrolment(local, PARENT, 1, policy(), local_consent=True, supported=[CAP])

    def test_same_policy_after_restart_preserves_local_pause_and_acknowledged_revision(self):
        paused = node.emergency_release(active())
        from_json = __import__("json").loads(__import__("json").dumps(paused))
        record = node.load_record(from_json)
        self.assertEqual(record["revision"], 1)
        self.assertTrue(record["paused"])
        self.assertEqual(record["policy"], policy())

    def test_offline_or_unsupported_update_keeps_revision_but_never_arms_input(self):
        joined = active()
        before = copy.deepcopy(joined)
        for supported, connected in (([], True), ([CAP], False)):
            with self.subTest(supported=supported, connected=connected):
                status = node.runtime_status(joined, supported=supported, connected=connected)
                self.assertEqual(status["role"], "node")
                self.assertFalse(status["can_arm"])
        self.assertTrue(node.runtime_status(joined, supported=[CAP], connected=True)["can_arm"])
        self.assertEqual(joined, before)

    def test_safe_recovery_accepts_wholly_malformed_preference_copies(self):
        for original in (None, [], {"peers": 5, "node_mode": None},
                         {"peers": ["broken"], "node_revocations": "broken"}):
            with self.subTest(original=original):
                recovered = node.recover_full(original, local_consent=True)
                self.assertEqual(node.runtime_role(recovered), "full")
                self.assertEqual(recovered["peers"], [])


if __name__ == "__main__":
    unittest.main()
