import unittest

from core import screen_view_request as wire


class ScreenViewRequestTests(unittest.TestCase):
    def test_request_and_cancel_use_exact_versioned_fields(self):
        request = {"type": wire.REQUEST, "version": 1, "request": "a" * 32, "profile": "expanded"}
        cancel = {"type": wire.CANCEL, "version": 1, "request": "a" * 32}
        self.assertEqual(wire.read(request), request)
        self.assertEqual(wire.read(cancel), cancel)

    def test_request_rejects_invalid_identity_profile_and_extra_fields(self):
        valid = {"type": wire.REQUEST, "version": 1, "request": "a" * 32, "profile": "small"}
        for changed in (
            dict(valid, version=True),
            dict(valid, request="A" * 32),
            dict(valid, profile="unknown"),
            dict(valid, profile=[]),
            dict(valid, extra=True),
        ):
            with self.subTest(changed=changed):
                self.assertIsNone(wire.read(changed))

    def test_result_statuses_and_fields_are_bounded(self):
        message = wire.result("a" * 32, "pending")
        self.assertTrue(wire.valid_result(message))
        self.assertFalse(wire.valid_result(dict(message, extra=True)))
        self.assertFalse(wire.valid_result(dict(message, status="approved")))


if __name__ == "__main__":
    unittest.main()
