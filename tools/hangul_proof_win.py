"""The Han/Yeong and Hanja keys through Windows' real hooks and SendInput, on an interactive desktop.

  python tools/hangul_proof_win.py <log file>

Capture: an unmarked SendInput of VK_HANGUL and VK_HANJA, standing in for the keyboard, read
through capture_win.Hooks. Injection: input_injector.inject_key("hangul"/"hanja") read back by a
plain low-level hook of this script's own, which sees Beamer's mark. Neither toggles anything
on a machine with no Korean IME. Run it elevated: UIPI silently drops SendInput while an elevated
window has focus, and every check then sees nothing. Each check prints PASS or FAIL; the exit
status is the number of failures."""

import ctypes
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT)]

import capture_win  # noqa: E402
import input_injector  # noqa: E402

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
VK_HANGUL, VK_HANJA = 0x15, 0x19
WM_KEYUP, WM_SYSKEYUP, WM_QUIT = 0x0101, 0x0105, 0x0012
LLKHF_INJECTED = 0x10

lines = []
failures = []


def log(text):
    lines.append(text)
    print(text, flush=True)


def check(name, ok, detail=""):
    log(("PASS " if ok else "FAIL ") + name + ("" if ok else f": {detail}"))
    if not ok:
        failures.append(name)


def send_unmarked(vk, down):
    flags = 0 if down else input_injector.KEYEVENTF_KEYUP
    key = input_injector.KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
    event = input_injector.INPUT(type=input_injector.INPUT_KEYBOARD, union=input_injector._INPUTUNION(ki=key))
    sent = user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(event))
    if sent != 1:
        raise ctypes.WinError(ctypes.get_last_error())


def proof_capture():
    seen = []

    def on_key(name, down, vk, us):
        if vk in (VK_HANGUL, VK_HANJA):
            seen.append((name, down, vk))
            return True
        return False

    hooks = capture_win.Hooks(on_key, lambda *a: False, lambda *a: None)
    hooks.start()
    try:
        for vk in (VK_HANGUL, VK_HANJA):
            send_unmarked(vk, True)
            send_unmarked(vk, False)
        time.sleep(0.5)
    finally:
        hooks.stop()
    log(f"capture saw {seen}")
    check("VK_HANGUL captures as hangul", ("hangul", True, VK_HANGUL) in seen, seen)
    check("VK_HANJA captures as hanja", ("hanja", True, VK_HANJA) in seen, seen)


def proof_inject():
    seen = []
    ready = threading.Event()
    thread_id = []
    proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, proc_type, wintypes.HINSTANCE, wintypes.DWORD]
    user32.SetWindowsHookExW.restype = wintypes.HHOOK

    def proc(code, wparam, lparam):
        if code == 0:
            data = ctypes.cast(lparam, ctypes.POINTER(capture_win.KBDLLHOOKSTRUCT)).contents
            if data.vkCode in (VK_HANGUL, VK_HANJA):
                seen.append((data.vkCode, wparam not in (WM_KEYUP, WM_SYSKEYUP),
                             bool(data.flags & LLKHF_INJECTED), data.dwExtraInfo == input_injector.INJECTED_MARK))
                return 1
        return user32.CallNextHookEx(None, code, wparam, lparam)

    callback = proc_type(proc)

    def run():
        thread_id.append(kernel32.GetCurrentThreadId())
        handle = user32.SetWindowsHookExW(13, callback, None, 0)
        ready.set()
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            pass
        user32.UnhookWindowsHookEx(handle)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    ready.wait(5)
    for name in ("hangul", "hanja"):
        input_injector.inject_key(name, True)
        input_injector.inject_key(name, False)
    time.sleep(0.5)
    user32.PostThreadMessageW(thread_id[0], WM_QUIT, 0, 0)
    thread.join(2)
    log(f"injection seen {seen}")
    check("inject_key('hangul') presses and releases VK_HANGUL, marked as Beamer's",
          seen[:2] == [(VK_HANGUL, True, True, True), (VK_HANGUL, False, True, True)], seen)
    check("inject_key('hanja') presses and releases VK_HANJA, marked as Beamer's",
          seen[2:4] == [(VK_HANJA, True, True, True), (VK_HANJA, False, True, True)], seen)


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    try:
        proof_capture()
        proof_inject()
    except Exception as exc:  # the log must say why, since nobody watches this window
        check("harness ran", False, repr(exc))
    log(f"{len(failures)} failure(s)")
    if out:
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sys.exit(len(failures))
