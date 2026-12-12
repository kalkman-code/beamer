"""Pure arithmetic of tools/measure_live_crossing_linux.py; runs on any host."""
import unittest

from tools.measure_live_crossing_linux import delivered_hz, gpu_windows, json_stream, percentile


class LiveCrossingArithmetic(unittest.TestCase):
    def test_percentile_is_the_nearest_rank(self):
        self.assertEqual(percentile([], .95), 0.0)
        self.assertEqual(percentile(list(range(1, 101)), .95), 95)
        self.assertEqual(percentile([3, 1, 2], .5), 2)

    def test_delivered_rate_ignores_pauses_between_crossings(self):
        first = [i / 60 for i in range(61)]
        second = [5 + i / 30 for i in range(31)]
        self.assertAlmostEqual(delivered_hz(first + second), 90 / 2, places=6)
        self.assertEqual(delivered_hz([1.0]), 0.0)
        self.assertEqual(delivered_hz([]), 0.0)

    def test_stream_keeps_complete_objects_of_a_stopped_run(self):
        text = '[\n{"period": {"duration": 100.0}},\n{"period": {"duration": 100.0}},\n{"period": {"dur'
        self.assertEqual(len(json_stream(text)), 2)
        self.assertEqual(json_stream(""), [])

    def test_gpu_windows_take_only_samples_wholly_inside(self):
        sample = lambda busy: {"period": {"duration": 100.0}, "engines": {"Render/3D": {"busy": busy}},
                               "frequency": {"actual": 300.0}, "power": {"GPU": 0.5}}
        samples = [sample(0.0), sample(10.0), sample(30.0), sample(0.0)]
        out = gpu_windows(samples, 100.0, [("effect", 100.1, 100.3), ("idle", 100.0, 100.1), ("none", 99, 99.5)])
        self.assertEqual(out["effect"]["samples"], 2)
        self.assertEqual(out["effect"]["busy_percent"]["Render/3D"], 20.0)
        self.assertEqual(out["idle"]["busy_percent"]["Render/3D"], 0.0)
        self.assertEqual(out["none"]["samples"], 0)
        self.assertIsNone(out["none"]["freq_actual_mhz"])

    def test_client_render_busy_is_summed_per_name_and_averaged_over_the_window(self):
        client = lambda name, busy: {"name": name, "engine-classes": {"Render/3D": {"busy": str(busy)}}}
        samples = [{"period": {"duration": 100.0}, "clients": {"1": client("gnome-shell", 4), "2": client("gnome-shell", 2)}},
                   {"period": {"duration": 100.0}, "clients": {"1": client("gnome-shell", 0), "3": client("idle", 0)}}]
        out = gpu_windows(samples, 0.0, [("all", 0.0, 0.2)])["all"]
        self.assertEqual(out["render_busy_by_client"], {"gnome-shell": 3.0})


if __name__ == "__main__":
    unittest.main()
