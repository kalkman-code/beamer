import unittest
from types import SimpleNamespace
from unittest import mock

from mac_app import desktop_mac


class MeasurementTests(unittest.TestCase):
    def test_quartz_rotation_and_unknown_dimensions(self):
        quartz = SimpleNamespace(
            CGDisplayBounds=lambda ident: SimpleNamespace(origin=SimpleNamespace(x=0, y=0), size=SimpleNamespace(width=1080, height=1920)),
            CGDisplayScreenSize=lambda ident: SimpleNamespace(width=480 if ident == 1 else 0, height=270 if ident == 1 else 0),
            CGDisplayRotation=lambda ident: 90)
        with mock.patch.object(desktop_mac, "_require", return_value=quartz), \
                mock.patch.object(desktop_mac, "display_ids", return_value=[1, 2]):
            result = desktop_mac.measured_display_map()
        self.assertEqual((result["0"].mm_width, result["0"].mm_height), (270, 480))
        self.assertFalse(hasattr(result["1"], "mm_width"))


if __name__ == "__main__":
    unittest.main()
