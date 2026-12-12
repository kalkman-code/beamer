"""Actual Qt settings and shared update code, suitable for a packaged-component run."""

import tempfile
from pathlib import Path
import unittest

import app_config
from core import crossing_designs as designs, protocol, settings_sync, updates


ME, PEER = (protocol.id_text(bytes([value]) * 16) for value in (1, 2))


class TodoNextQtTests(unittest.TestCase):
    def test_beta_manifest_is_checked_when_github_is_offline(self):
        found = []
        checker = updates.Checker("1.6.0-beta.16", lambda: True, found.append,
            fetcher=lambda: (_ for _ in ()).throw(OSError("synthetic offline")),
            beta_fetcher=lambda: b'{"version":"1.6.0-beta.17"}')
        checker.check_once()
        self.assertEqual([item.version for item in found], ["1.6.0-beta.17"])

    def test_last_seam_reset_survives_qt_persistence_and_stale_relay(self):
        config = app_config.default_config()
        config.machine_id = ME
        config.crossing_designs = designs.with_override({}, PEER, "notch", {"glow_style": "beam"})
        stale = settings_sync.pc_values(config)["crossing_designs"]
        config.crossing_designs = designs.without_override(config.crossing_designs, PEER, "notch")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            initial = app_config.load_settings(path)
            initial["machine_id"] = ME
            app_config.write_settings(path, initial)
            app_config.save_config(path, config)
            restored = app_config.load_config(path, unpaired_ok=True)
        receiver = app_config.default_config()
        receiver.machine_id = PEER
        settings_sync.apply_pc(receiver, settings_sync.pc_values(restored))
        settings_sync.apply_pc(receiver, {"crossing_designs": stale})
        self.assertEqual(designs.resolve_arrival({"glow_style": "glow"},
            receiver.crossing_designs, ME, PEER, "notch"), {"glow_style": "glow"})
