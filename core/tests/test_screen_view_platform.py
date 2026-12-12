import unittest
from types import SimpleNamespace

from core.screen_view_platform import qualified_decoder, qualified_source


class ScreenViewPlatformTests(unittest.TestCase):
    def test_source_requires_explicit_availability_and_fresh_safety_api(self):
        source = SimpleNamespace(
            available=lambda: True, observe_safety=lambda: True,
            request_approval=lambda *_args: None, start=lambda *_args: None,
            stop=lambda *_args: None, request_keyframe=lambda: None,
        )
        self.assertIs(qualified_source(source), source)
        source.observe_safety = None
        self.assertIsNone(qualified_source(source))
        source.observe_safety = lambda: True
        source.available = lambda: False
        self.assertIsNone(qualified_source(source))

    def test_decoder_requires_explicit_availability_and_factory(self):
        decoder = SimpleNamespace(available=lambda: True,
                                  create_decoder=lambda profile: object())
        self.assertIs(qualified_decoder(decoder), decoder.create_decoder)
        decoder.available = lambda: False
        self.assertIsNone(qualified_decoder(decoder))

    def test_decoder_rejects_offer_factory_without_explicit_qualification(self):
        decoder = SimpleNamespace(available=lambda: True,
                                  create_decoder=lambda offer: object())
        self.assertIsNone(qualified_decoder(decoder))
        decoder = SimpleNamespace(create_decoder=lambda profile: object())
        self.assertIsNone(qualified_decoder(decoder))


if __name__ == "__main__":
    unittest.main()
