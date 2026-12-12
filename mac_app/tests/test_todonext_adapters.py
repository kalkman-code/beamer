"""Actual Mac settings and shared update code, suitable for a packaged-component run."""

import tempfile
from pathlib import Path
import unittest

import config
import settings_store
from core import crossing_designs as designs, protocol, settings_sync, updates


ME, PEER = (protocol.id_text(bytes([value]) * 16) for value in (1, 2))


class TodoNextMacTests(unittest.TestCase):
    def test_beta_manifest_is_checked_when_github_is_offline(self):
        found = []
        checker = updates.Checker("1.6.0-beta.16", lambda: True, found.append,
            fetcher=lambda: (_ for _ in ()).throw(OSError("synthetic offline")),
            beta_fetcher=lambda: b'{"version":"1.6.0-beta.17"}')
        checker.check_once()
        self.assertEqual([item.version for item in found], ["1.6.0-beta.17"])

    def test_last_seam_reset_survives_mac_persistence_and_stale_relay(self):
        raw = settings_store.config_to_raw(config.parse_config({"host": "", "port": 24800, "auth_token": "",
               "crossing": {"crossing_designs": designs.with_override(
                   {}, PEER, "notch", {"glow_style": "beam"})}}))
        raw["machine_id"] = ME
        stale = settings_sync.mac_values(raw)["crossing_designs"]
        raw["crossing"]["crossing_designs"] = designs.without_override(
            raw["crossing"]["crossing_designs"], PEER, "notch")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            store = settings_store.SettingsStore(path)
            current = store.current()
            current["machine_id"] = ME
            current["crossing"]["crossing_designs"] = raw["crossing"]["crossing_designs"]
            store.save_settings(current)
            restored = settings_store.SettingsStore(path).load_settings()
        receiver = {"machine_id": PEER, "crossing": {}}
        receiver = settings_sync.apply_mac(receiver, settings_sync.mac_values(restored))
        receiver = settings_sync.apply_mac(receiver, {"crossing_designs": stale})
        self.assertEqual(designs.resolve_arrival({"glow_style": "glow"},
            receiver["crossing"]["crossing_designs"], ME, PEER, "notch"), {"glow_style": "glow"})
