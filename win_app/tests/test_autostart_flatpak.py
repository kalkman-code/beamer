import unittest

import autostart_flatpak
import portal
from win_app.tests.portal_fakes import FakeBus


class BackgroundBus(FakeBus):
    REQUESTS = FakeBus.REQUESTS | {"RequestBackground"}


class FlatpakAutostartTests(unittest.TestCase):
    def request(self, enabled, answer):
        bus = BackgroundBus()
        self.addCleanup(bus.close)
        bus.answers["RequestBackground"] = answer
        return bus, lambda: autostart_flatpak.request_enabled(enabled, connect=lambda: bus)

    def test_enable_sends_installed_launcher_and_confirms_response(self):
        bus, request = self.request(True, (0, {"background": True, "autostart": True}))
        self.assertTrue(request())
        self.assertTrue(bus.closed)
        self.assertEqual(bus.signatures, [("RequestBackground", "sa{sv}")])
        parent, options = bus.made("RequestBackground")[0]
        self.assertEqual(parent, "")
        self.assertEqual(options["commandline"], ("as", ["beamer", "--hidden"]))
        self.assertEqual(options["autostart"], ("b", True))

    def test_disable_requires_confirmed_false(self):
        _bus, request = self.request(False, (0, {"autostart": False}))
        self.assertFalse(request())

    def test_denial_cancellation_and_missing_confirmation_raise(self):
        for answer in ((1, {}), (2, {}), (0, {}), (0, {"autostart": False}),
                       (0, {"autostart": 1})):
            with self.subTest(answer=answer):
                bus, request = self.request(True, answer)
                with self.assertRaises(OSError):
                    request()
                self.assertTrue(bus.closed)

    def test_transport_failure_raises_and_closes_connection(self):
        bus, request = self.request(True, (0, {}))
        bus.failures["RequestBackground"] = portal.PortalError("unavailable")
        with self.assertRaisesRegex(OSError, "unavailable"):
            request()
        self.assertTrue(bus.closed)

    def test_module_exposes_no_implicit_status_request(self):
        self.assertFalse(hasattr(autostart_flatpak, "is_enabled"))


if __name__ == "__main__":
    unittest.main()
