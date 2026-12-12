import unittest

from core import node_receiver_runtime as node_mode


class NodeModeRecordTests(unittest.TestCase):
    def setUp(self):
        self.node_id = "EREREREREREREREREREREQ"
        self.parent_id = "IiIiIiIiIiIiIiIiIiIiIg"
        self.record = {
            "schema": 1,
            "role": "node",
            "parent_id": self.parent_id,
            "generation": 3,
            "revision": 8,
            "consent": True,
            "paused": False,
            "policy": {"capabilities": ["crossing", "design"]},
        }

    def test_legacy_settings_select_full_mode(self):
        self.assertEqual(node_mode.load_record({}), node_mode.FULL_RECORD)

    def test_valid_node_record_is_copied_and_normalised(self):
        result = node_mode.load_record({"node_mode": self.record}, {"crossing", "design"})
        self.assertEqual(result, self.record)
        self.assertIsNot(result, self.record)
        self.assertIsNot(result["policy"], self.record["policy"])

    def test_invalid_node_record_requires_recovery_instead_of_full_mode(self):
        for record in (
            {**self.record, "parent_id": "bad"},
            {**self.record, "schema": True},
            {**self.record, "generation": 0},
            {**self.record, "revision": -1},
            {**self.record, "consent": False},
            {**self.record, "unexpected": True},
            {**self.record, "policy": {"capabilities": ["crossing", "crossing"]}},
        ):
            with self.subTest(record=record):
                with self.assertRaises(node_mode.RecoveryRequired):
                    node_mode.load_record({"node_mode": record}, {"crossing", "design"})

    def test_incoming_policy_requires_the_current_parent_membership_and_new_revision(self):
        envelope = {
            "parent_id": self.parent_id,
            "generation": 3,
            "revision": 9,
            "policy": {"capabilities": ["crossing"]},
        }
        self.assertEqual(node_mode.accept_policy(self.record, envelope, {"crossing", "design"}),
                         {**self.record, "revision": 9, "policy": envelope["policy"]})
        for changed in (
            {**envelope, "parent_id": self.node_id},
            {**envelope, "generation": 2},
            {**envelope, "revision": 8},
            {**envelope, "revision": 7},
            {**envelope, "policy": {"capabilities": ["commands"]}},
        ):
            with self.subTest(envelope=changed):
                with self.assertRaises(node_mode.PolicyRejected):
                    node_mode.accept_policy(self.record, changed, {"crossing", "design"})

    def test_local_pause_and_leave_revoke_policy_acceptance(self):
        envelope = {"parent_id": self.parent_id, "generation": 3, "revision": 9,
                    "policy": {"capabilities": ["crossing"]}}
        for state in ({**self.record, "paused": True}, {**self.record, "consent": False}):
            with self.subTest(state=state):
                with self.assertRaises(node_mode.PolicyRejected):
                    node_mode.accept_policy(state, envelope, {"crossing", "design"})

    def test_incoming_policy_rejects_invalid_capability_allowlists(self):
        for supported, capability in (
            (None, "crossing"),
            ("crossing", "c"),
            ({"crossing": True}, "crossing"),
            (["crossing", ""], "crossing"),
            (["crossing", 42], "crossing"),
        ):
            envelope = {"parent_id": self.parent_id, "generation": 3, "revision": 9,
                        "policy": {"capabilities": [capability]}}
            with self.subTest(supported=supported):
                with self.assertRaises(node_mode.PolicyRejected):
                    node_mode.accept_policy(self.record, envelope, supported)

    def test_paused_record_has_no_effective_grants_and_preserves_saved_policy(self):
        saved = {**self.record, "paused": True}
        result = node_mode.load_record({"node_mode": saved}, {"crossing", "design"})
        self.assertEqual(result["policy"], {"capabilities": []})
        self.assertEqual(saved["policy"], {"capabilities": ["crossing", "design"]})
        self.assertEqual(result["revision"], saved["revision"])
        resumed = node_mode.load_record({"node_mode": {**saved, "paused": False}}, {"crossing", "design"})
        self.assertEqual(resumed["policy"], saved["policy"])

    def test_saved_capabilities_without_local_support_require_recovery(self):
        for paused in (False, True):
            with self.subTest(paused=paused):
                with self.assertRaises(node_mode.RecoveryRequired):
                    node_mode.load_record({"node_mode": {**self.record, "paused": paused}})

    def test_saved_capabilities_require_a_valid_complete_local_allowlist(self):
        for supported in (None, "crossing", {"crossing": True}, ["crossing", ""],
                          ["crossing", 42], {"crossing"}):
            with self.subTest(supported=supported):
                with self.assertRaises(node_mode.RecoveryRequired):
                    node_mode.load_record({"node_mode": self.record}, supported)

    def test_empty_policy_loads_without_any_local_grants(self):
        saved = {**self.record, "policy": {"capabilities": []}}
        self.assertEqual(node_mode.load_record({"node_mode": saved}), saved)


if __name__ == "__main__":
    unittest.main()
