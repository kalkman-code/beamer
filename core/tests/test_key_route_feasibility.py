"""Probe the existing media representation without opening hooks or posting events."""

import ast
from pathlib import Path
import unittest

from core import keytable, protocol


ROOT = Path(__file__).resolve().parents[2]


def definitions(path, names):
    tree = ast.parse((ROOT / path).read_text())
    nodes = [node for node in tree.body if
             isinstance(node, ast.FunctionDef) and node.name in names or
             isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and
             target.id in names for target in node.targets) or
             isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and
             node.target.id in names]
    for node in nodes:
        if isinstance(node, ast.AnnAssign):
            node.annotation = ast.Name(id="dict", ctx=ast.Load())
    values = {}
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])), path, "exec"), values)
    return values


class MediaFeasibility(unittest.TestCase):
    def test_mac_system_defined_press_and_release_retain_media_intent(self):
        media = definitions("mac_app/media_keys.py", {
            "NX_SUBTYPE_AUX_CONTROL_BUTTONS", "NX_KEY_NAMES", "_KEY_STATE_DOWN", "decode"})
        for code, name in ((0, "volume_up"), (1, "volume_down"), (7, "volume_mute"),
                           (16, "media_play_pause"), (17, "media_next"), (18, "media_prev")):
            for state, down in ((0x0A, True), (0x0B, False)):
                decoded = media["decode"](8, (code << 16) | (state << 8))
                self.assertEqual(decoded, (name, down, False))
                message = protocol.key_msg("keydown" if down else "keyup", name, seq=1)
                self.assertEqual(protocol.read_input(message)["key"], name)

    def test_windows_and_x11_share_the_six_preset_key_names(self):
        windows = definitions("win_app/capture_win.py", {"VK_TO_NAME"})["VK_TO_NAME"]
        for vk, evdev, name in ((0xAD, 113, "volume_mute"), (0xAE, 114, "volume_down"),
                               (0xAF, 115, "volume_up"), (0xB0, 163, "media_next"),
                               (0xB1, 165, "media_prev"), (0xB3, 164, "media_play_pause")):
            self.assertEqual(windows[vk], name)
            self.assertEqual(keytable.EVDEV_NAMES[evdev], name)


if __name__ == "__main__":
    unittest.main()
