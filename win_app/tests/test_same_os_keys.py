"""Windows to Windows (WIRE.md section 7, same family): every physical modifier pressed on one PC is
pressed as the same key on the other, over real links, in either style and in either direction. The
press goes from the capture's name for the key, through LinkSender and the key table, over a link
to a LinkResponder, and is checked against the key the Windows injector would press for the name
that arrived. Caps Lock goes the same way, from the hook to what the other PC types."""

import ctypes
import unittest
from unittest import mock

from links_rig import make_config

import capture_win
import input_injector
import sender
from core import protocol, receiver
from core.return_edge import Rect
from core.tests import responder_harness as harness
from core.tests.responder_harness import B, HERE, TOKENS, Machine, entry, wait_for

MONITORS = [Rect(0, 0, 1920, 1080)]
MODIFIER_VKS = {
    0xA0: "Left Shift", 0xA1: "Right Shift", 0xA2: "Left Ctrl", 0xA3: "Right Ctrl",
    0x5B: "Left Windows", 0x5C: "Right Windows", 0xA4: "Left Alt", 0xA5: "Right Alt or AltGr",
}


class _Pair:
    """`near` drives `far`, both Windows."""

    near, far = B, HERE
    near_caps = far_caps = harness.CAPS

    def setUp(self):
        token = TOKENS[B]
        self.machine = Machine([entry(self.near, "Near", platform="windows", token=token)], own=self.far, name="Far",
                               caps=self.far_caps).start()
        self.addCleanup(self.machine.stop)
        peer = entry(self.far, "Far", token=token, host="127.0.0.1", port=self.machine.port, side="left", linked=False,
                     platform="windows")
        self.settings = harness.Settings([peer], [{"peer": protocol.id_text(self.far), "kind": "edge"}])
        self.settings.data["machine_id"] = protocol.id_text(self.near)
        book = receiver.PeerBook(self.settings.load, self.settings.save)
        self.sender = sender.LinkSender(
            book,
            lambda: {"id": self.near, "name": "Near", "platform": "windows", "app": "1.5.0", "caps": list(self.near_caps), "port": 24820},
            zones=lambda: self.settings.data["zones"],
            desktop=harness.FakeDesktop(MONITORS, (0, 500)),
            clipboard=harness.FakeClipboard("near"),
            is_local=lambda host: False,
            arrival_callback=lambda edge, x, y: None,
            status_callback=lambda connected, detail: None,
        )
        self.sender.on_alert = lambda title, message: None

    def start(self, style):
        self.sender.start(make_config(machine_id=protocol.id_text(self.near), modifier_style=style))
        self.addCleanup(self.sender.stop)
        self.assertTrue(wait_for(lambda: self.sender.connected, 5), self.sender.status)
        self.assertTrue(self.sender.set_redirecting(True))
        self.assertTrue(wait_for(lambda: self.machine.owners and self.machine.owners[-1] == self.near))


class _Modifiers(_Pair):
    def pressed_there(self, style):
        self.start(style)
        for vk in MODIFIER_VKS:
            name = capture_win.VK_TO_NAME[vk]
            self.sender.on_key(name, True, vk)
            self.sender.on_key(name, False, vk)
        self.assertTrue(wait_for(lambda: len([c for c in self.machine.injected() if c[0] == "key"]) == 2 * len(MODIFIER_VKS)))
        keys = [call for call in self.machine.injected() if call[0] == "key"]
        return [(input_injector.VK_MAP[name], down) for _, name, down in keys]

    def check(self, style):
        expected = [(vk, down) for vk in MODIFIER_VKS for down in (True, False)]
        got = self.pressed_there(style)
        self.assertEqual(got, expected, [(MODIFIER_VKS.get(vk, hex(vk)), down) for vk, down in got])

    def test_every_modifier_arrives_as_itself_in_the_semantic_style(self):
        self.check("semantic")

    def test_every_modifier_arrives_as_itself_in_the_positional_style(self):
        self.check("positional")


class NearDrivesFar(_Modifiers, unittest.TestCase):
    near, far = B, HERE


class FarDrivesNear(_Modifiers, unittest.TestCase):
    near, far = HERE, B


class _HookData(ctypes.Structure):
    _fields_ = [("vkCode", ctypes.c_ulong), ("scanCode", ctypes.c_ulong), ("flags", ctypes.c_ulong),
                ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]


def _letters(character):
    """VkKeyScanW on a US layout: the key, and whether Shift is needed for this case."""
    return (ord(character.upper()) | (0x100 if character.isupper() else 0)) if character.isalpha() else -1


class CapsLockBetweenTwoPcs(_Pair, unittest.TestCase):
    """GitHub issue 64. K, Caps Lock, K, Caps Lock, K pressed on one PC while it drives another,
    from its keyboard hook to what the other PC types: the hook's own code names each key, the
    sender sends it over a real link, and the receiver's own planning types it against that PC's
    Caps Lock. Only the Win32 calls are stood in for."""

    near_caps = far_caps = [*harness.CAPS, "caps_case"]

    def drive(self, near_lock, far_lock):
        hooks = capture_win.Hooks(self.sender.on_key, mock.Mock(), mock.Mock())
        hooks._state.caps_lock = near_lock
        if "caps_case" in self.near_caps:
            # As the app does, which says the capability and joins its capture to the sender together.
            self.sender.caps_case = hooks.follow_caps_lock
            self.sender.caps_lock_sent = hooks.caps_lock_sent
        self.start("semantic")

        far = {"lock": far_lock, "caps_down": False, "typed": [], "held": {}, "mods": set()}

        def typed_there(name, down, cased):
            if name == "caps_lock":
                if down and not far["caps_down"]:
                    far["lock"] = not far["lock"]
                far["caps_down"] = down
                return
            plan = input_injector.plan_key_inputs(name, down, far["mods"], far["held"], _letters, lambda vk: 0x25,
                                                  caps_lock=far["lock"] if cased else None)
            vk, code, flags = plan[0]
            if down:
                far["typed"].append(chr(code) if flags & input_injector.KEYEVENTF_UNICODE
                                    else (chr(vk) if far["lock"] else chr(vk).lower()))

        injector = self.machine.injector
        injector.inject_key = lambda name, down, us=None: typed_there(name, down, False)
        injector.inject_cased_key = lambda name, down, us=None: typed_there(name, down, True)

        translate = lambda vk, scan, keyboard: chr(vk) if keyboard[capture_win.VK_CAPITAL] else chr(vk).lower()  # noqa: E731
        with mock.patch.object(capture_win, "KBDLLHOOKSTRUCT", _HookData, create=True), \
                mock.patch.object(capture_win, "user32", mock.Mock(CallNextHookEx=lambda *a: 99)), \
                mock.patch.object(capture_win, "_to_unicode", translate):
            for vk, scan in ((0x4B, 0x25), (0x14, 0x3A), (0x4B, 0x25), (0x14, 0x3A), (0x4B, 0x25)):
                for message in (capture_win.WM_KEYDOWN, capture_win.WM_KEYUP):
                    data = _HookData(vk, scan, 0, 0, 0)
                    self.assertEqual(hooks._keyboard_proc(capture_win.HC_ACTION, message, ctypes.byref(data)), 1)
        self.assertTrue(wait_for(lambda: len(far["typed"]) == 3), far["typed"])
        self.assertEqual(hooks._state.caps_lock, near_lock, "the driving PC's own lock moved")
        return "".join(far["typed"]), far["lock"]

    def expected(self, near_lock, far_lock):
        """Each press turns the case over, starting from the driving PC's own lock."""
        return "KkK" if near_lock else "kKk"

    def check(self, near_lock, far_lock):
        typed, lock = self.drive(near_lock, far_lock)
        self.assertEqual(typed, self.expected(near_lock, far_lock))
        self.assertEqual(lock, far_lock, "two presses leave the driven PC's lock as it was")

    def test_both_locks_off(self):
        self.check(False, False)

    def test_the_driving_pcs_lock_on(self):
        self.check(True, False)

    def test_the_driven_pcs_lock_on(self):
        self.check(False, True)

    def test_both_locks_on(self):
        self.check(True, True)


class CapsLockToAPcWithoutTheCapability(CapsLockBetweenTwoPcs):
    """An updated PC driving one that is not: it sends what 1.5.21 sends, letters in the case its
    own lock gives, and the other types them as 1.5.21 does."""

    far_caps = harness.CAPS

    def expected(self, near_lock, far_lock):
        if near_lock:
            return "KKK"  # a capital with no Shift held is typed as text
        return "KkK" if far_lock else "kKk"  # a plain key, with the driven PC's lock applied


class CapsLockFromAPcWithoutTheCapability(CapsLockToAPcWithoutTheCapability):
    """And one that is not driving an updated PC: the same again, so mixed versions stay as they are."""

    near_caps, far_caps = harness.CAPS, [*harness.CAPS, "caps_case"]


if __name__ == "__main__":
    unittest.main()
