"""Mac runner only, synthetic settings and native Files module."""
import copy
import tempfile
from pathlib import Path
import unittest

from core import protocol
from settings_store import SettingsStore
from pinned_portal_settings import PinnedPortalSettings


class PinnedPortalSettingsTests(unittest.TestCase):
    def test_pinned_settings_remain_local_and_receive_off(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory) / "settings.json")
            store.load()
            store.set_files(files_receive=False)
            self.assertFalse(store.current()["pinned_portal"]["enabled"])
            self.assertEqual(store.current()["pinned_portal"]["idle_opacity"], 30)
            target = {"enabled": True, "receive_enabled": True, "peer_id": protocol.id_text(b"p" * 16),
                      "screen_id": "primary", "position": "bottom_left", "size": "standard", "idle_opacity": 45}
            store.set_pinned_portal(target)
            store.load()
            self.assertEqual(store.current()["pinned_portal"], target)
            self.assertFalse(store.current()["files_receive"])

    def test_native_controls_preserve_destination_when_toggles_change(self):
        changes = []
        ident = protocol.id_text(b"p" * 16)
        state = {"config": {"enabled": False, "receive_enabled": False, "peer_id": ident,
                 "screen_id": "primary", "position": "right", "size": "standard", "idle_opacity": 30},
                 "peers": [{"id": b"p" * 16, "name": "Desk", "eligible": True}],
                 "displays": [{"id": "primary", "name": "Display", "primary": True}],
                 "supported": True, "reason": "", "text": ""}
        def save(**value):
            changes.append(value)
            state['config'].update(value)
            return True

        page = PinnedPortalSettings.alloc().init().configure(lambda: copy.deepcopy(state), save)
        self.assertEqual(page.peer.indexOfSelectedItem(), 1)
        self.assertEqual(page.idle_opacity.value, 30)
        menus = {name: list(getattr(page, name).itemArray()) for name in ('peer', 'screen', 'position')}
        page.save(enabled=True)
        page._opacity_changed(55)
        self.assertEqual(changes, [{"enabled": True}, {"idle_opacity": 55}])
        self.assertTrue(page.enabled.value)
        self.assertEqual(page.idle_opacity.value, 55)
        for name, items in menus.items():
            self.assertEqual(list(getattr(page, name).itemArray()), items, name)
        page.save(position='top_left')
        self.assertEqual(list(page.position.itemArray()), menus['position'])
        self.assertEqual(page.position.titleOfSelectedItem(), 'Top left')
        state['peers'] = [{**state['peers'][0], 'name': 'Renamed desk'}]
        page.refresh()
        self.assertEqual(page.peer.titleOfSelectedItem(), 'Renamed desk')
        state['peers'] = []
        page.refresh()
        self.assertEqual(page.peer.titleOfSelectedItem(), 'Saved choice is unavailable')
        self.assertEqual(page._choices['peer_id'][page.peer.indexOfSelectedItem()][1], ident)


if __name__ == "__main__":
    unittest.main()
