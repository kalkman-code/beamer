import ast
import base64
from pathlib import Path
import subprocess
import sys
from types import ModuleType, SimpleNamespace
import unittest

from core import clipboard, feature_flags, input_blocked, protocol
from core.tests import pngs
from core.tests.app_methods import load_methods


ROOT = Path(__file__).resolve().parents[2]
TOKEN = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")
OLD_VERSION = "v1.5.14"


def _old_source(path):
    return subprocess.check_output(["git", "show", f"{OLD_VERSION}:{path}"], cwd=ROOT, text=True)


def _old_protocol():
    module = ModuleType("historic_protocol")
    exec(compile(_old_source("core/protocol.py"), f"{OLD_VERSION}:core/protocol.py", "exec"), module.__dict__)
    return module


def _old_method(path, name, namespace):
    tree = ast.parse(_old_source(path))
    node = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)
    node.returns = None
    for argument in node.args.args:
        argument.annotation = None
    exec(compile(ast.Module(body=[node], type_ignores=[]), f"{OLD_VERSION}:{path}", "exec"), namespace)
    return namespace[name]


def _native_caps(platform):
    if platform == "macos":
        tree = ast.parse((ROOT / "mac_app/bridge.py").read_text())
        caps = ast.literal_eval(next(node.value for node in tree.body if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "CAPABILITIES" for target in node.targets)))
        caps = ["file_drag_v1" if cap == "ping_rtt" else cap for cap in caps]
        caps = feature_flags.headless_capabilities(caps)
    else:
        cls = load_methods("win_app/kvm_bridge_win.py", "WindowsApplication", ["_identity"], dict(
            protocol=protocol, feature_flags=feature_flags, input_blocked=input_blocked, OWN_PLATFORM="windows", VERSION="1.6.0",
            pointer_style_overlay=SimpleNamespace(supported=lambda: True),
            machine_name=lambda name: name, platform_parts=SimpleNamespace(WAYLAND=False), sys=sys))
        app = cls()
        app._config = SimpleNamespace(name="Synthetic", machine_id=protocol.id_text(b"a" * 16),
                                      headless_viewer_enabled=False)
        app._settings_port = 24820
        app.file_drag = object()
        app.audio_service = None
        app.groups = None
        caps = app._identity()["caps"]
    return protocol.caps_for_peer(caps, "windows" if platform == "macos" else "macos")


class MixedClipboardCapabilities(unittest.TestCase):
    def test_1_5_14_handshake_keeps_image_and_drag_caps_in_both_initiator_roles(self):
        old = _old_protocol()
        legacy_caps = ["clipboard", "clipboard_image", "text"]
        for platform in ("macos", "windows"):
            native_caps = _native_caps(platform)
            for new_initiates in (True, False):
                with self.subTest(platform=platform, new_initiates=new_initiates):
                    client_protocol, server_protocol = ((protocol, old) if new_initiates else (old, protocol))
                    client_caps = native_caps if new_initiates else legacy_caps
                    server_caps = legacy_caps if new_initiates else native_caps
                    client = client_protocol.LinkSession(TOKEN, client_protocol.ROLE_INITIATOR)
                    server = server_protocol.LinkSession(TOKEN, server_protocol.ROLE_RESPONDER)
                    server.accept_preamble(client.preamble())
                    client.accept_preamble(server.preamble())
                    hello = client_protocol.hello_v6(b"a" * 16, "Synthetic A", platform, "1.6.0",
                                                     client_caps, 24820)
                    read_hello = server_protocol.read_hello(server.open(client.seal(hello)[4:]))
                    if new_initiates:
                        self.assertIn("clipboard_image", read_hello["caps"])
                        self.assertIn("file_drag_v1", read_hello["caps"])
                    welcome = server_protocol.welcome_v6(b"b" * 16, "Synthetic B", platform,
                                                         "1.5.14" if new_initiates else "1.6.0",
                                                         server_caps, True)
                    read_welcome = client_protocol.read_welcome(client.open(server.seal(welcome)[4:]))
                    if not new_initiates:
                        self.assertIn("clipboard_image", read_welcome["caps"])
                        self.assertIn("file_drag_v1", read_welcome["caps"])

    def test_native_drag_identity_keeps_legacy_image_and_drag_capabilities(self):
        for platform in ("macos", "windows"):
            with self.subTest(platform=platform):
                caps = _native_caps(platform)
                self.assertIn("clipboard_image", caps)
                self.assertIn("clipboard_v2", caps)
                self.assertIn("file_drag_v1", caps)
                self.assertTrue(set(protocol.FILE_DRAG_REQUIRED).issubset(caps))
                self.assertIn("files_v1", caps)
                self.assertIn("display_peer_v1", caps)
                self.assertNotIn("identify_screens", caps)
                self.assertLessEqual(len(caps), protocol.MAX_CAPS)

    def test_1_5_14_sender_queues_legacy_image_to_native_drag_identity(self):
        old = _old_protocol()
        post = _old_method("core/link.py", "post", dict(protocol=old, _CAP_FOR={}))
        for platform in ("macos", "windows"):
            with self.subTest(platform=platform):
                queued = []
                sender = SimpleNamespace(_live=True, _caps=frozenset(_native_caps(platform)),
                                         _enqueue=lambda message, **kwargs: queued.append(message) or True)
                self.assertTrue(post(sender, old.clipboard_msg(image=pngs.png())))
                self.assertEqual(len(queued), 1)
                self.assertEqual(protocol.read_clipboard(queued[0])["image"], pngs.png())

    def test_native_sender_sends_initial_legacy_image_to_1_5_14_receiver(self):
        old = _old_protocol()
        sent = []
        channel = clipboard.ClipboardChannel(lambda peer, message: sent.append(message) or True,
                                            lambda *args: True)
        self.assertTrue(channel.send(b"b" * 16, {"representations": {"image/png": pngs.png()}},
                                     ("clipboard", "clipboard_image")))
        self.assertEqual(old.read_clipboard(sent[0])["image"], pngs.png())


if __name__ == "__main__":
    unittest.main()
