import unittest
from unittest.mock import Mock, patch

from core import feature_flags


class ServicesTests(unittest.TestCase):
    def service(self):
        from core.research_desktop import Services
        self.power = Mock()
        self.lens = Mock(active=True)
        self.lens.set_enabled.return_value = True
        self.owner = [None]
        self.safe = [True]
        return Services(self.power, lambda: self.lens, lambda: self.owner[0], lambda: self.safe[0])

    def test_default_off_does_not_start_native_lens(self):
        service = self.service()
        self.assertFalse(service.set_enabled(True))
        self.lens.set_enabled.assert_not_called()

    def test_queued_message_is_bound_to_its_original_transport(self):
        service = self.service()
        current = [True]
        with patch.object(feature_flags, "PEER_AWAKE_ENABLED", True):
            service.receive(b"a" * 16, dict(type="desk_power", data=dict(action="awake", lease_seconds=15)),
                            lambda: current[0])
            current[0] = False
            service.tick()
        self.power.receive.assert_not_called()

    def test_queue_is_bounded_and_copies_validated_messages(self):
        service = self.service()
        payload = dict(type="desk_power", data=dict(action="awake", lease_seconds=15))
        with patch.object(feature_flags, "PEER_AWAKE_ENABLED", True):
            for _ in range(100):
                service.receive(b"a" * 16, payload, lambda: True)
            payload["data"]["action"] = "lock"
            service.tick()
        self.assertEqual(self.power.receive.call_count, 32)
        self.assertEqual(self.power.receive.call_args.args[1]["data"]["action"], "awake")

    def test_lens_stops_on_owner_change_and_does_not_reopen(self):
        service = self.service()
        with patch.object(feature_flags, "PRESENTER_LENS_ENABLED", True):
            self.assertTrue(service.set_enabled(True))
            self.owner[0] = b"a" * 16
            service.tick()
            service.tick()
        self.assertEqual(self.lens.set_enabled.call_args.args, (False,))

    def test_permission_loss_releases_awake_and_lens_before_queued_action(self):
        service = self.service()
        with patch.object(feature_flags, "PRESENTER_LENS_ENABLED", True):
            service.set_enabled(True)
            self.safe[0] = False
            service.tick()
        self.power.tick.assert_called_once_with(available=False)
        self.lens.set_enabled.assert_called_with(False)

    def test_close_is_terminal_and_activity_is_serviced_on_tick(self):
        service = self.service()
        service.activity()
        self.power.activity.assert_not_called()
        service.tick()
        self.power.activity.assert_called_once()
        service.close()
        service.tick()
        self.assertFalse(service.set_enabled(True))
        self.power.close.assert_called_once()
