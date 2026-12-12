"""Native event construction with recording sinks; never posts to the desktop."""

import unittest
from unittest.mock import patch

import AppKit
import input_injector_mac as injector
import media_keys
from bridge import _default_system_event_converter


class RoutedMediaConstruction(unittest.TestCase):
    def test_six_media_keys_round_trip_without_posting(self):
        recorded = []
        with patch.object(injector, "_post", side_effect=recorded.append):
            for name in ("media_play_pause", "media_next", "media_prev",
                         "volume_up", "volume_down", "volume_mute"):
                for down in (True, False):
                    injector.inject_key(name, down)
                    subtype, data = _default_system_event_converter(recorded[-1])
                    self.assertEqual(media_keys.decode(subtype, data), (name, down, False))
                    event = AppKit.NSEvent.eventWithCGEvent_(recorded[-1])
                    self.assertEqual(int(event.type()), 14)
        self.assertEqual(len(recorded), 12)


if __name__ == "__main__":
    unittest.main()
