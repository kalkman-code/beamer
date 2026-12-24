"""Native virtual desktop controls in a separate process."""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import AppKit
import local_actions_ui
from core import return_edge, virtual_desktops


class LocalActionControls(unittest.TestCase):
    def setUp(self):
        AppKit.NSApplication.sharedApplication()
        self.geometry = mock.patch.object(local_actions_ui.desktop_mac, "stable_display_map", return_value={
            "screen": return_edge.Rect(0, 0, 100, 100)})
        self.geometry.start()
        self.addCleanup(self.geometry.stop)
        self.enterContext(mock.patch.object(local_actions_ui.shell_windows_mac, "windows", return_value=[]))
        controller = SimpleNamespace(cfg=SimpleNamespace(virtual_desktops=virtual_desktops.normalise(None)),
                                     local_actions=mock.Mock(), book=SimpleNamespace(peers=lambda: []),
                                     local_actions_backend=SimpleNamespace(state=lambda **_options: {"permission": True},
                                         displays=lambda: {"screen": return_edge.Rect(0, 0, 100, 100)},
                                         machine_zones=lambda _: []))
        self.window = SimpleNamespace(controller=controller, _changed=mock.Mock())
        self.editor = local_actions_ui.Editor(self.window)

    def tearDown(self):
        for recorder in self.editor.shortcut_controls.values():
            recorder.cancel()

    def grab(self, name):
        folder = os.environ.get("SSHCORNER_GRAB")
        if not folder:
            return
        view = self.editor.module.view
        view.setFrameSize_((680, max(400, view.fittingSize().height)))
        view.layoutSubtreeIfNeeded()
        rep = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
        view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
        rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(
            os.path.join(folder, name), True)

    def test_upgrade_has_no_enabled_actions(self):
        self.assertFalse(self.editor.enabled.value)
        self.assertEqual(self.editor.config["actions"], [])

    def test_map_assignment_selects_the_connected_screen_without_rewriting_its_index(self):
        rect = return_edge.Rect(0, 0, 100, 100)
        self.window.controller.local_actions_backend.displays = lambda: {"screen": rect, "0": rect}
        saved = dict(id="map", display="0", action="next", shape="edge", edge="left", enabled=True)
        self.editor.load({"actions": [saved]})
        self.editor.select_row("map")
        self.assertEqual(self.editor.display.value, "screen")
        self.assertEqual(self.editor.display.popup.numberOfItems(), 1)
        self.assertEqual(self.editor.config["actions"][0]["display"], "0")

    def test_independent_wrap_stretch_roundtrips_and_draws_preview(self):
        self.editor.action.value = "wrap"
        self.editor.edge.value = "left"
        self.editor.enabled.value = True
        self.editor.geometry["start"].value = 25
        self.editor.geometry["end"].value = 75
        self.editor.apply_row()
        row = self.window.controller.cfg.virtual_desktops["actions"][0]
        self.assertEqual(row["span"], [.25, .75])
        self.assertEqual(self.editor.drawing.row["action"], "wrap")
        self.assertIn("opposite edge", self.editor.preview_note.text)
        self.assertIn("Left", self.editor.drawing.accessibilityLabel())

    def test_invalid_rectangle_does_not_replace_existing_action(self):
        self.editor.action.value = "escape"
        self.editor.shape.value = "rectangle"
        self.editor.geometry["x"].value = 90
        self.editor.geometry["width"].value = 20
        self.editor.apply_row()
        self.assertEqual(self.editor.config["actions"], [])

    def test_numbered_checked_shows_only_what_is_saved(self):
        key = self.editor.numbered_index.value
        # No shortcut recorded for this desktop: the tick cannot be given, so it is not offered.
        self.assertFalse(self.editor.numbered_checked.enabled)
        # A press while unavailable is refused, as a click is.
        self.editor.numbered_checked._toggle()
        self.assertFalse(self.editor.numbered_checked.value)
        self.assertFalse(self.window.controller.cfg.virtual_desktops["numbered_checked"].get(key, False))
        self.editor.record_numbered("ctrl+1")
        self.assertTrue(self.editor.numbered_checked.enabled)
        self.editor.numbered_checked._toggle()
        self.assertTrue(self.editor.numbered_checked.value)
        self.assertTrue(self.window.controller.cfg.virtual_desktops["numbered_checked"][key])

    def test_recording_an_override_invalidates_its_checked_destination(self):
        self.editor.mark_checked("normal", True)
        self.editor.record("normal", "ctrl+1")
        self.assertFalse(self.editor.config["setup_checked"]["normal"])

    def test_ssh_action_selects_peer_and_custom_target_then_reloads(self):
        peer_id = "AQEBAQEBAQEBAQEBAQEBAQ"
        self.window.controller.book.peers = lambda: [dict(id=peer_id, name="Build server", host="192.0.2.20",
                                                          port=24820, platform="linux", in_use=True)]
        self.editor.refresh_machines()
        self.editor.action.value = "ssh"
        self.editor.shape.value = "corner"
        self.editor.ssh_peer.value = peer_id
        self.editor.enabled.value = True
        self.editor.preview()
        self.grab("mac-ssh-peer.png")
        self.editor.apply_row()
        peer_row = self.editor.config["actions"][0]
        self.assertEqual(peer_row["ssh"], {"host": "192.0.2.20", "user": __import__("getpass").getuser(),
                                            "port": 22, "peer": peer_id})
        self.editor.saved.value = peer_row["id"]
        self.editor.ssh_peer.value = ""
        self.editor.ssh_entry.setStringValue_("sam@lab.example:2222")
        self.editor.preview()
        self.grab("mac-ssh-other.png")
        self.editor.apply_row()
        self.editor.load(self.window.controller.cfg.virtual_desktops)
        row = self.editor.config["actions"][0]
        self.assertEqual(row["ssh"], {"host": "lab.example", "user": "sam", "port": 2222})
        self.assertEqual(row["shape"], "corner")


if __name__ == "__main__":
    unittest.main()
