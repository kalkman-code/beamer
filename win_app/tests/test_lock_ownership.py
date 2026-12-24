"""Windows capture, sender, wire, receiver and injection with synthetic native state.

Only Win32 translation and delivery are replaced. This cannot qualify a physical
Windows pair, but distinguishes a physical keypad scan from a forced numeric VK.
"""

import ctypes
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import capture_win
import input_injector as injector
from core import receiver
from core.tests import test_linux_accents as accents
from core.tests.test_windows_accent_releases import HookData


PAD = ((0x60, 0x2D, 82), (0x61, 0x23, 79), (0x62, 0x28, 80),
       (0x63, 0x22, 81), (0x64, 0x25, 75), (0x65, 0x0C, 76),
       (0x66, 0x27, 77), (0x67, 0x24, 71), (0x68, 0x26, 72),
       (0x69, 0x21, 73), (0x6E, 0x2E, 83))
SCANS = {0x41: 30, 0x14: 58, 0x90: 69, 0xA0: 42,
         **{vk: scan for vk, _, scan in PAD}}


class Computer:
    def __init__(self, caps, num):
        self.caps, self.num = caps, num
        self.down = set()
        self.output, self.plans = [], []
        self.mods, self.chars, self.named = set(), {}, {}
        self.sender = accents.AccentTests.link_sender()
        self.hooks = capture_win.Hooks(self.sender.on_key, None, None)
        self.hooks._state.caps_lock = caps
        self.link = SimpleNamespace(held={}, key_route_held=set(), pointer_gesture=[])
        self.responder = SimpleNamespace(
            _injector_module=lambda: injector, _links={"source": self.link},
            _lease_modes=(), _pending_releases={}, _interrupt_screen_consent=lambda: None)

    def accept(self, vk, scan, flags):
        down = not flags & 2
        first = down and vk not in self.down
        if vk == 0x14 and first:
            self.caps = not self.caps
        if vk == 0x90 and first:
            self.num = not self.num
        if down:
            self.down.add(vk)
        else:
            self.down.discard(vk)
            return
        if flags & 4:
            self.output.append(chr(scan))
        elif vk == 0x41:
            self.output.append("A" if self.caps != (0xA0 in self.down) else "a")
        elif flags & 8:
            entry = next((entry for entry in PAD if entry[2] == scan), None)
            if entry:
                self.output.append(entry[0] if self.num else entry[1])
        elif vk in {entry[0] for entry in PAD}:
            # A forced VK_NUMPADn already selects a number before TranslateMessage.
            self.output.append(vk)
        elif vk in {entry[1] for entry in PAD}:
            self.output.append(vk)

    def key(self, vk, down, scan=None, flags=0, mark=0):
        scan = SCANS.get(vk, 0) if scan is None else scan
        data = HookData(vk, scan, flags, 0, mark)

        def accepted(*_):
            self.accept(vk, scan, 0 if down else 2)
            return 99

        def translate(_vk, _scan, state):
            return "A" if bool(state.get(0x14)) != bool(state.get(0x10)) else "a"

        with patch.object(capture_win, "KBDLLHOOKSTRUCT", HookData, create=True), \
                patch.object(capture_win, "user32", SimpleNamespace(CallNextHookEx=accepted)), \
                patch.object(capture_win, "_to_unicode", translate):
            return self.hooks._keyboard_proc(capture_win.HC_ACTION,
                capture_win.WM_KEYDOWN if down else capture_win.WM_KEYUP, ctypes.byref(data))

    def deliver(self, messages):
        def send(*inputs):
            for event in inputs:
                key = event.union.ki
                vk, scan, flags = key.wVk, key.wScan, key.dwFlags
                self.plans.append((vk, scan, flags))
                # The hook sees injected lock presses, but never forwards them again.
                if vk in (0x14, 0x90):
                    self.key(vk, not flags & 2, scan,
                             capture_win.LLKHF_INJECTED, injector.INJECTED_MARK)
                else:
                    self.accept(vk, scan, flags)

        with patch.multiple(injector, _mods_down=self.mods, _char_vk_down=self.chars,
                            _named_down=self.named), \
                patch.object(injector, "_vk_key_scan", lambda ch: 0x141 if ch == "A" else 0x41), \
                patch.object(injector, "_key_at", lambda us: (0x41, "a")), \
                patch.object(injector, "_map_virtual_key", lambda vk: SCANS.get(vk, 0)), \
                patch.object(injector, "_send_input", send):
            for message in messages:
                receiver.LinkResponder._inject_locked(self.responder, self.link, message)

    def stroke_to(self, target, vk, scan=None):
        for down in (True, False):
            self.key(vk, down, scan)
        target.deliver(accents.AccentTests.messages(self.sender))


class LockOwnershipTests(unittest.TestCase):
    def test_letters_follow_recipient_caps_in_both_directions_with_shift(self):
        for a_caps in (False, True):
            for b_caps in (False, True):
                for shift in (False, True):
                    with self.subTest(a=a_caps, b=b_caps, shift=shift):
                        a, b = Computer(a_caps, True), Computer(b_caps, False)
                        for source, target, expected in ((a, b, b_caps), (b, a, a_caps)):
                            if shift:
                                source.key(0xA0, True)
                            source.stroke_to(target, 0x41)
                            if shift:
                                source.key(0xA0, False)
                                target.deliver(accents.AccentTests.messages(source.sender))
                            self.assertEqual(target.output, ["A" if expected != shift else "a"])
                            self.assertEqual(target.chars, {})
                            self.assertEqual(target.link.held, {})
                        self.assertEqual((a.caps, b.caps), (a_caps, b_caps))
                        self.assertEqual((a.num, b.num), (True, False))

    def test_keypad_follows_recipient_num_lock_in_both_directions(self):
        for a_num in (False, True):
            for b_num in (False, True):
                for numeric_vk, navigation_vk, scan in PAD:
                    with self.subTest(a=a_num, b=b_num, scan=scan):
                        a, b = Computer(False, a_num), Computer(True, b_num)
                        for source, target in ((a, b), (b, a)):
                            source.stroke_to(target, numeric_vk if source.num else navigation_vk, scan)
                            self.assertEqual(target.output, [numeric_vk if target.num else navigation_vk])
                            self.assertEqual(target.plans,
                                             [(numeric_vk, scan, 8), (numeric_vk, scan, 10)])
                            self.assertEqual(target.named, {})
                            self.assertEqual(target.link.held, {})
                        self.assertEqual((a.num, b.num), (a_num, b_num))
                        self.assertEqual((a.caps, b.caps), (False, True))

    def test_remote_lock_repeats_only_toggle_recipient_and_return_preserves_source(self):
        a, b = Computer(True, False), Computer(False, True)
        for vk in (0x14, 0x90):
            for down in (True, True, False):
                a.key(vk, down)
            b.deliver(accents.AccentTests.messages(a.sender))
        self.assertEqual((a.caps, a.num, b.caps, b.num), (True, False, True, False))
        self.assertTrue(a.hooks._state.caps_lock)
        self.assertTrue(b.hooks._state.caps_lock)
        self.assertEqual(accents.AccentTests.messages(b.sender), [])
        a.sender._owner.on = None
        a.stroke_to(b, 0x41)
        a.stroke_to(b, 0x23, 79)
        self.assertEqual(a.output, ["A", 0x23])
        self.assertEqual(b.output, [])
        self.assertEqual((a.caps, a.num, b.caps, b.num), (True, False, True, False))


class CapsCaseOwnershipTests(unittest.TestCase):
    def _pair(self, a_caps, b_caps, *, a_num=True, b_num=False, caps_case=True):
        a, b = Computer(a_caps, a_num), Computer(b_caps, b_num)
        caps = frozenset({"caps_case"}) if caps_case else frozenset()
        for src, dst in ((a, b), (b, a)):
            src.sender.links.caps = lambda _peer, c=caps: c
            src.sender.caps_case = src.hooks.follow_caps_lock
            src.sender.caps_lock_sent = src.hooks.caps_lock_sent
            src.sender._follow_caps_case(src.sender.owner)
            dst.link.caps = caps
            dst.link.own_caps = caps
        return a, b

    def _deliver_with_caps(self, target, messages):
        with patch.object(injector, "caps_lock_on", side_effect=lambda: target.caps):
            target.deliver(messages)

    def test_caps_case_follows_forwarded_caps_lock_in_both_directions(self):
        for a_caps in (False, True):
            for b_caps in (False, True):
                with self.subTest(a=a_caps, b=b_caps):
                    a, b = self._pair(a_caps, b_caps, caps_case=True)
                    for src, dst, src_initial, dst_initial in ((a, b, a_caps, b_caps), (b, a, b_caps, a_caps)):
                        dst.output.clear()
                        for vk in (0x41, 0x14, 0x41, 0x14, 0x41):
                            for down in (True, False):
                                src.key(vk, down)
                        self._deliver_with_caps(dst, accents.AccentTests.messages(src.sender))
                        expected = ["A", "a", "A"] if src_initial else ["a", "A", "a"]
                        self.assertEqual(dst.output, expected)
                        self.assertEqual(src.caps, src_initial)
                        self.assertEqual(src.hooks._state.caps_lock, src_initial)
                        self.assertEqual(dst.caps, dst_initial)
                        self.assertEqual(dst.chars, {})
                        self.assertEqual(dst.link.held, {})

    def test_caps_case_preserves_num_lock_scancode_and_chords(self):
        a, b = self._pair(True, False, a_num=False, b_num=True, caps_case=True)
        a.stroke_to(b, 0x23, 79)  # keypad 1 with Num Lock off on source, on at recipient
        self.assertEqual(b.output, [0x61])
        self.assertEqual(b.plans, [(0x61, 79, 8), (0x61, 79, 10)])

        # Ctrl+A still injects the real VK even when sender/receiver Caps Lock states disagree.
        mods = {"ctrl"}
        chars = {}
        plan = injector.plan_key_inputs(
            "a", True, mods, chars,
            lambda ch: 0x141 if ch == "A" else 0x41, lambda vk: SCANS.get(vk, 0),
            us="a", place_lookup=lambda us: (0x41, "a"), caps_lock=True,
        )
        self.assertEqual(plan, [(0x41, 30, 0)])

    def test_a_letter_typed_by_place_keeps_the_senders_case_under_this_pcs_caps_lock(self):
        for sent, us, vk, here in (("ф", "a", 0x41, "a"), ("a", "a", 0x41, "ф"), ("ж", ";", 0xBA, "ö")):
            for upper in (False, True):
                for shift in (False, True):
                    for caps in (False, True):
                        with self.subTest(sent=sent, here=here, upper=upper, shift=shift, caps=caps):
                            character = sent.upper() if upper else sent
                            chars = {}
                            plan = injector.plan_key_inputs(
                                character, True, {"shift"} if shift else set(), chars,
                                lambda ch: -1, lambda key: 30, us=us,
                                place_lookup=lambda key: (vk, here), caps_lock=caps,
                            )
                            if (shift ^ caps) == upper:
                                self.assertEqual(plan, [(vk, 30, 0)])
                                self.assertEqual(chars, {character: vk})
                            else:
                                typed = here.upper() if upper else here
                                self.assertEqual(plan, [(0, ord(typed), injector.KEYEVENTF_UNICODE)])
                                self.assertEqual(chars, {})

    def test_a_letter_placed_by_a_legacy_peer_or_chord_stays_a_real_key(self):
        for mods, caps in ((set(), None), ({"ctrl"}, True)):
            with self.subTest(mods=mods, caps=caps):
                plan = injector.plan_key_inputs(
                    "ф", True, set(mods), {}, lambda ch: -1, lambda key: 30, us="a",
                    place_lookup=lambda key: (0x41, "a"), caps_lock=caps,
                )
                self.assertEqual(plan, [(0x41, 30, 0)])

    def test_split_input_mode_gates_caps_case_tracking(self):
        from core import protocol
        from links_rig import B, Rig, make_config

        rig = Rig()
        rig.links.caps_of[B] = frozenset({"caps_case"})
        hooks = capture_win.Hooks(rig.sender.on_key, None, None)
        hooks._state.caps_lock = False
        rig.sender.caps_case = hooks.follow_caps_lock
        rig.sender.caps_lock_sent = hooks.caps_lock_sent

        # Mouse-only mode: keyboard stays local so caps_case tracking stays off.
        rig.sender.update_config(make_config(input_mode="mouse"))
        rig.sender.set_redirecting(True)
        rig.inbound(B, {"type": protocol.MSG_ACCEPT, "data": {"route": rig.sender._owner.route, "inputs": "mouse"}})
        self.assertEqual(rig.sender.owner, B)
        self.assertIsNone(hooks._state.sent_caps_lock)

        # Switching to "both" returns home and enables caps_case on the next visit.
        rig.sender.update_config(make_config(input_mode="both"))
        self.assertIsNone(hooks._state.sent_caps_lock)
        rig.sender.set_redirecting(True)
        rig.accept_take()
        self.assertEqual(rig.sender.owner, B)
        self.assertIs(hooks._state.sent_caps_lock, False)

        # Keyboard-only mode also tracks forwarded Caps Lock presses.
        rig.sender.update_config(make_config(input_mode="keyboard"))
        rig.sender.set_redirecting(True)
        rig.inbound(B, {"type": protocol.MSG_ACCEPT, "data": {"route": rig.sender._owner.route, "inputs": "keyboard"}})
        self.assertEqual(rig.sender.owner, B)
        self.assertIs(hooks._state.sent_caps_lock, False)
        rig.sender.on_key("caps_lock", True, 0x14)
        rig.sender.on_key("caps_lock", False, 0x14)
        self.assertIs(hooks._state.sent_caps_lock, True)

        # Returning home resets sent_caps_lock.
        rig.sender.set_redirecting(False)
        self.assertIsNone(hooks._state.sent_caps_lock)

    def test_wayland_and_x11_captures_follow_forwarded_caps_lock(self):
        import capture_portal
        import capture_x11

        class FakeKeymap:
            def core_mods(self, mask):
                return mask

            def keysym(self, keycode, mods, group):
                return ord("K") if mods & capture_x11.LOCK_MASK else ord("k")

            def text(self, keysym):
                return chr(keysym)

        # Wayland capture_portal
        portal_events = []
        portal_hooks = capture_portal.Hooks(
            lambda *args: portal_events.append(args) or True, lambda *a: False, lambda *a: None,
        )
        portal_hooks._keymap = FakeKeymap()
        portal_hooks._mods = (0, 0, 0, 0)
        device = object()
        portal_hooks.follow_caps_lock(True)
        portal_hooks._key_event(37, True, device)
        portal_hooks._key_event(37, False, device)
        portal_hooks.caps_lock_sent()
        portal_hooks._key_event(37, True, device)
        portal_hooks._key_event(37, False, device)
        portal_hooks.follow_caps_lock(False)
        portal_hooks._key_event(37, True, device)
        portal_hooks._key_event(37, False, device)
        self.assertEqual([ev[0] for ev in portal_events if ev[1]], ["k", "K", "k"])

        # X11 capture_x11
        x11_events = []
        x11_hooks = capture_x11.Hooks(
            lambda *args: x11_events.append(args) or True, lambda *a: False, lambda *a: None,
        )
        x11_hooks._connection = SimpleNamespace(keymap=FakeKeymap(), state=lambda: (0, 0))
        x11_hooks.follow_caps_lock(True)
        x11_hooks._key(37 + capture_x11.KEYCODE_OFFSET, True, 0, 0, True)
        x11_hooks._key(37 + capture_x11.KEYCODE_OFFSET, False, 0, 0, True)
        x11_hooks.caps_lock_sent()
        # Even if X server mods still report LOCK_MASK=0, _sent_caps_lock produces uppercase "K".
        x11_hooks._key(37 + capture_x11.KEYCODE_OFFSET, True, 0, 0, True)
        x11_hooks._key(37 + capture_x11.KEYCODE_OFFSET, False, 0, 0, True)
        x11_hooks.follow_caps_lock(False)
        x11_hooks._key(37 + capture_x11.KEYCODE_OFFSET, True, 0, 0, True)
        x11_hooks._key(37 + capture_x11.KEYCODE_OFFSET, False, 0, 0, True)
        self.assertEqual([ev[0] for ev in x11_events if ev[1]], ["k", "K", "k"])


if __name__ == "__main__":
    unittest.main()
