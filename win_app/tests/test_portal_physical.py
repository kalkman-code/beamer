"""Native display metadata fixtures; no capture APIs are called."""

import ctypes as c
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class PhysicalDisplayTests(unittest.TestCase):
    def windows(self, technology=5, *, mismatch=False):
        import portal_physical as physical
        class Function:
            def __init__(self, run): self.run = run
            def __call__(self, *args): return self.run(*args)
        def sizes(flags, paths, modes):
            paths._obj.value = modes._obj.value = 1
            return 0
        def query(flags, path_count, paths, mode_count, modes, topology):
            path = paths[0]
            path.flags = path.source.statusFlags = path.target.statusFlags = 1
            path.source.adapter.low = path.target.adapter.low = 23
            path.source.id, path.target.id = 7, 9
            path.target.targetAvailable = 1
            path.target.outputTechnology = technology
            mode = modes[0]
            mode.infoType, mode.id, mode.adapter.low = 1, 99 if mismatch else 7, 23
            mode.data.source.width, mode.data.source.height = 1920, 1080
            return 0
        def info(value):
            item = value._obj
            if isinstance(item, physical._SourceName):
                text = "\\\\.\\DISPLAY1"
                target = item.name
            else:
                text = "\\\\?\\DISPLAY#SYNTHETIC#123"
                target = item.path
                item.flags = 4
                item.outputTechnology = technology
            for index, unit in enumerate(text.encode("utf-16-le")[::2]):
                target[index] = unit
            return 0
        class User32:
            GetDisplayConfigBufferSizes = Function(sizes)
            QueryDisplayConfig = Function(query)
            DisplayConfigGetDeviceInfo = Function(info)
        return physical._windows_displays(User32())

    def test_windows_physical_connector_is_bound_to_gdi_source_and_monitor_identity(self):
        displays = self.windows()
        self.assertEqual(len(displays), 1)
        self.assertEqual(displays[0][0], "\\\\.\\DISPLAY1")
        self.assertEqual(displays[0][2], (0, 0, 1920, 1080))
        self.assertIn("SYNTHETIC", displays[0][1])

    def test_windows_virtual_wireless_unknown_and_stale_modes_are_unavailable(self):
        for technology in (15, 16, 17, 0xffffffff, 99):
            self.assertEqual(self.windows(technology), [])
        self.assertEqual(self.windows(mismatch=True), [])

    def test_x11_requires_connected_physical_connector_and_valid_edid(self):
        from portal_physical import physical_edid
        edid = bytearray(128)
        edid[:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
        edid[-1] = -sum(edid) % 256
        self.assertTrue(physical_edid("eDP-1", bytes(edid)))
        self.assertTrue(physical_edid("HDMI-A-0", bytes(edid)))
        self.assertFalse(physical_edid("VIRTUAL-1", bytes(edid)))
        self.assertFalse(physical_edid("DUMMY0", bytes(edid)))
        self.assertFalse(physical_edid("DP-1", bytes(edid[:-1]) + b"\x01"))


if __name__ == "__main__":
    unittest.main()
