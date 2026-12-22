#!/usr/bin/env python3
"""Paired Mac/PC live check script for Beamer 1.6.4 J6:
- Todo L140 (PR #52 / PR #53): RU/EN keyboard layout synchronisation (focus arrival,
  Mac bare Fn toggle, bare Alt+Shift toggle, ordinary modifier chords, asymmetric
  opt-in capability renegotiation, and stale-visit safety).
- Todo L138: Mac-to-peer triple-Esc come-home and pointer restoration (opt-in off,
  single/double/interrupted/slow/auto-repeat Esc pass-through, and rapid 3x Esc return).

Safety rules:
- Never reads or modifies installed Beamer settings (Mac uses --store; PC stays in memory).
- Never touches system volume or sends signals to unrelated processes.
- Restores the original macOS TIS / Windows HKL input source in a finally block when
  native layout switching is enabled.
- Compares ~/Library/Logs/DiagnosticReports filenames before and after on macOS.

Typical paired run (do not run while a game is running on the PC):

  1. On Windows PC (192.0.2.10):
       win_app\\.venv\\Scripts\\python.exe -B ^
         tools\\j6_keyboard_esc_live.py pc --port 24791 --control-port 24792 ^
         --mac-id <MAC_ID> --mac-host 192.0.2.20 --native-hkl --seconds 600

  2. On Mac (192.0.2.20):
       # Generate a synthetic store and print the Mac peer ID first:
       python3 -B tools/j6_keyboard_esc_live.py mac --store /tmp/j6-live-store ^
         --pc 192.0.2.10:24791 --pc-control 192.0.2.10:24792 --scenario setup

       # Run both L140 and L138 live checks against the PC receiver:
       python3 -B tools/j6_keyboard_esc_live.py mac --store /tmp/j6-live-store ^
         --pc 192.0.2.10:24791 --pc-control 192.0.2.10:24792 --native-tis --scenario all ^
         --output /tmp/j6-live-results.json

  3. Print the full operator guide (including hands-on physical keyboard checks):
       python3 -B tools/j6_keyboard_esc_live.py guide
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

ROOT = Path(os.environ.get("BEAMER_J6_SOURCE") or Path(__file__).resolve().parents[1])
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Throwaway synthetic pairing token for isolated test-store runs only.
SYNTHETIC_TOKEN = base64.urlsafe_b64encode(bytes(range(17, 49))).decode("ascii").rstrip("=")
PC_ID = bytes((20 + i) % 256 for i in range(1, 17))
MAC_BOUNDS = (0, 0, 1728, 1117)

# macOS virtual keycodes used by QuartzEventTranslator in mac_app/bridge.py.
MAC_KEY_A = 0x00
MAC_KEY_TAB = 0x30
MAC_KEY_ESC = 0x35
MAC_KEY_SHIFT = 0x38
MAC_KEY_ALT = 0x3A
MAC_KEY_FN = 0x3F
MAC_FLAG_SHIFT = 1 << 17
MAC_FLAG_ALT = 1 << 19
MAC_FLAG_FN = 1 << 23


def emit(**fields: Any) -> None:
    print(json.dumps({"at": round(time.time(), 3), **fields}, ensure_ascii=False), flush=True)


def wait_for(predicate: Callable[[], Any], timeout: float = 10.0, step: float = 0.02) -> bool:
    deadline = time.monotonic() + float(timeout)
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def diagnostic_report_names(reports_dir: Optional[Path] = None) -> list[str]:
    folder = reports_dir if reports_dir is not None else Path.home() / "Library/Logs/DiagnosticReports"
    try:
        return sorted(item.name for item in folder.iterdir())
    except FileNotFoundError:
        return []


def added_diagnostic_reports(before: list[str], after: list[str]) -> list[str]:
    return sorted(set(after) - set(before))


def summarise_results(results: list[dict[str, Any]], *, added_reports: list[str]) -> dict[str, Any]:
    """Build the final machine-readable J6 live verification verdict."""
    failed = [item["name"] for item in results if not item.get("passed")]
    passed = not failed and not added_reports
    return {
        "passed": passed,
        "total": len(results),
        "failed": failed,
        "added_diagnostic_reports": list(added_reports),
        "scenarios": results,
    }


class ControlClient:
    """Line-delimited JSON RPC client for the PC receiver harness."""

    def __init__(self, host: str, port: int, timeout: float = 10.0) -> None:
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)

    def call(self, op: str, **params: Any) -> dict[str, Any]:
        payload = json.dumps({"op": op, **params}, separators=(",", ":")).encode("utf-8") + b"\n"
        with socket.create_connection((self.host, self.port), timeout=self.timeout) as sock:
            sock.settimeout(self.timeout)
            sock.sendall(payload)
            chunks = []
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
        raw = b"".join(chunks).split(b"\n", 1)[0].decode("utf-8")
        if not raw:
            raise RuntimeError(f"PC control server returned empty response for {op!r}")
        reply = json.loads(raw)
        if not reply.get("ok"):
            raise RuntimeError(f"PC control {op!r} failed: {reply.get('error')}")
        return reply


class _StubLanguageBackend:
    """In-memory RU/EN backend for wire-level runs without mutating OS layouts."""

    def __init__(self, initial: str = "en", installed: tuple[str, ...] = ("en", "ru")) -> None:
        self.language = initial
        self.installed = set(installed)
        self.history: list[str] = []

    def current_language(self) -> Optional[str]:
        return self.language

    def select_language(self, language: str, *, admit=None) -> bool:
        def op() -> bool:
            if language not in self.installed:
                return False
            self.language = language
            self.history.append(language)
            return True

        return bool(admit(op) if admit is not None else op())


class _PCControlServer:
    """Control socket exposing state queries and opt-in toggles on the PC harness."""

    def __init__(
        self,
        bind: str,
        port: int,
        machine,
        *,
        native_hkl: bool,
        language_backend,
        switch_log: list[dict[str, Any]],
        stop_event: threading.Event,
    ) -> None:
        self.bind = bind
        self.port = int(port)
        self.machine = machine
        self.native_hkl = native_hkl
        self.language_backend = language_backend
        self.switch_log = switch_log
        self.stop_event = stop_event
        self._lock = threading.Lock()
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> int:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.bind, self.port))
        sock.listen(8)
        sock.settimeout(0.25)
        self._sock = sock
        actual_port = sock.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, name="J6-PC-Control", daemon=True)
        self._thread.start()
        return actual_port

    def stop(self) -> None:
        self.stop_event.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    def _serve(self) -> None:
        assert self._sock is not None
        while not self.stop_event.is_set():
            try:
                conn, _addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(5.0)
                try:
                    data = conn.recv(65536).split(b"\n", 1)[0]
                    req = json.loads(data.decode("utf-8")) if data else {}
                    reply = self._handle(req)
                except Exception as exc:
                    reply = {"ok": False, "error": str(exc)}
                try:
                    conn.sendall(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
                except OSError:
                    pass

    def _handle(self, req: dict[str, Any]) -> dict[str, Any]:
        from core import protocol

        op = req.get("op")
        if op == "state":
            owner = self.machine.responder.owner
            keys = [
                {"key": call[1], "down": call[2]}
                for call in self.machine.injector.seen()
                if call[0] == "key"
            ]
            with self._lock:
                switches = list(self.switch_log)
            return {
                "ok": True,
                "native_hkl": self.native_hkl,
                "keyboard_sync": bool(self.machine.responder.keyboard_sync),
                "owner": protocol.id_text(owner) if owner is not None else None,
                "linked": [protocol.id_text(peer) for peer in self.machine.responder.links()],
                "current_language": self.language_backend.current_language(),
                "switches": switches,
                "keys": keys,
            }
        if op == "reset":
            self.machine.injector.calls.clear()
            with self._lock:
                self.switch_log.clear()
            if "language" in req and req["language"] in ("en", "ru"):
                self.language_backend.select_language(req["language"])
            return {"ok": True, "current_language": self.language_backend.current_language()}
        if op == "set_keyboard_sync":
            enabled = bool(req.get("enabled", False))
            self.machine.responder.keyboard_sync = enabled
            emit(event="pc_keyboard_sync_changed", enabled=enabled)
            return {"ok": True, "keyboard_sync": bool(self.machine.responder.keyboard_sync)}
        if op == "shutdown":
            self.stop_event.set()
            return {"ok": True}
        return {"ok": False, "error": f"unknown op {op!r}"}


def run_pc(args: argparse.Namespace) -> int:
    """Run the Windows PC receiver half of the paired J6 live check."""
    from core import keyboard_sync, protocol
    from core.tests.responder_harness import CAPS, Machine, entry

    if str(ROOT / "win_app") not in sys.path:
        sys.path.insert(0, str(ROOT / "win_app"))

    mac_id = protocol.read_id(args.mac_id)
    if mac_id is None:
        raise SystemExit(f"Invalid --mac-id {args.mac_id!r}")

    original_hkl_lang: Optional[str] = None
    if args.native_hkl:
        if sys.platform != "win32":
            raise SystemExit("--native-hkl requires Windows (win32)")
        import keyboard_language as win_kb

        language_backend = win_kb
        original_hkl_lang = win_kb.current_language()
        emit(event="pc_native_hkl_baseline", current_language=original_hkl_lang)
    else:
        language_backend = _StubLanguageBackend(initial=args.initial_language)

    caps = [*CAPS, protocol.INPUT_LANGUAGE_CAPABILITY]
    machine = Machine(
        [
            entry(
                mac_id,
                "J6 Mac",
                platform="macos",
                token=args.token,
                host=args.mac_host,
                port=args.mac_port,
                send=False,
                allow_drive=True,
            )
        ],
        zones=[],
        caps=caps,
        own=PC_ID,
        name="J6 PC",
    )
    machine.responder.keyboard_sync = bool(args.keyboard_sync)

    switch_log: list[dict[str, Any]] = []
    switch_lock = threading.Lock()

    def apply_language(code: str) -> bool:
        ok = bool(language_backend.select_language(code))
        with switch_lock:
            switch_log.append(
                {
                    "at": round(time.time(), 3),
                    "requested": code,
                    "ok": ok,
                    "after": language_backend.current_language(),
                }
            )
        emit(event="pc_layout_switch", requested=code, ok=ok, after=language_backend.current_language())
        return ok

    switcher = keyboard_sync.AsyncLayoutSwitcher(
        apply_language,
        current_language=language_backend.current_language,
    )
    machine.responder._layout_switcher = switcher
    machine.responder.start(args.port)
    if not wait_for(lambda: machine.responder.listening_port == args.port, timeout=10.0):
        raise SystemExit(f"PC responder never listened on port {args.port}")

    stop_event = threading.Event()
    control = _PCControlServer(
        args.bind,
        args.control_port,
        machine,
        native_hkl=args.native_hkl,
        language_backend=language_backend,
        switch_log=switch_log,
        stop_event=stop_event,
    )
    ctrl_port = control.start()
    emit(
        event="pc_ready",
        port=args.port,
        control_port=ctrl_port,
        pc_id=protocol.id_text(PC_ID),
        keyboard_sync=bool(machine.responder.keyboard_sync),
        native_hkl=args.native_hkl,
        current_language=language_backend.current_language(),
    )

    deadline = time.monotonic() + float(args.seconds)
    last_owner = None
    try:
        while not stop_event.is_set() and time.monotonic() < deadline:
            current_owner = machine.responder.owner
            if current_owner != last_owner:
                last_owner = current_owner
                emit(event="pc_owner", peer=protocol.id_text(current_owner) if current_owner else None)
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        control.stop()
        switcher.close(2.0)
        machine.stop()
        if args.native_hkl and original_hkl_lang in ("en", "ru"):
            restored = bool(language_backend.select_language(original_hkl_lang))
            emit(event="pc_hkl_restored", target=original_hkl_lang, ok=restored)
        emit(event="pc_stopped")
    return 0


def _ensure_mac_paths() -> None:
    for p in (str(ROOT / "mac_app"), str(ROOT / "mac_app" / "tests")):
        if p not in sys.path:
            sys.path.insert(0, p)


def _setup_mac_store(args: argparse.Namespace) -> dict[str, Any]:
    _ensure_mac_paths()
    from bridge_fakes import crossing_config
    from core import protocol
    from core.tests.responder_harness import entry
    from settings_store import SettingsStore, config_to_raw

    host, port_s = args.pc.rsplit(":", 1)
    store_dir = Path(args.store)
    store_dir.mkdir(parents=True, exist_ok=True)
    store = SettingsStore(store_dir / "settings.json")
    settings = store.current()
    pc_text = protocol.id_text(PC_ID)
    settings["port"] = args.mac_port
    settings["peers"] = [
        entry(
            PC_ID,
            "J6 PC",
            platform="windows",
            token=args.token,
            host=host,
            port=int(port_s),
            side="right",
            allow_drive=True,
        )
    ]
    settings["zones"] = [{"peer": pc_text, "kind": "edge"}]
    store.save_settings(settings)
    cfg = crossing_config(args.token, edge="right", resistance_px=40)
    cfg.host, cfg.port, cfg.auth_token, cfg.reconnect_interval_s = host, int(port_s), args.token, 0.05
    raw = config_to_raw(cfg)
    raw["keyboard_sync"] = True
    raw["escape_home"] = True
    store.save(raw)
    info = {
        "event": "mac_store_ready",
        "store": str(store_dir),
        "mac_id": store.current()["machine_id"],
        "pc_id": pc_text,
        "pc": args.pc,
    }
    emit(**info)
    return info


def _mac_preflight(args: argparse.Namespace) -> dict[str, Any]:
    _ensure_mac_paths()
    import keyboard_layout

    current = keyboard_layout.current_language() if sys.platform == "darwin" else None
    reports = diagnostic_report_names()
    info = {
        "event": "mac_preflight",
        "platform": sys.platform,
        "current_language": current,
        "diagnostic_reports_count": len(reports),
        "newest_diagnostic_report": reports[-1] if reports else None,
    }
    emit(**info)
    return info


def _send_mac_key(controller, quartz, keycode: int, *, down: bool, flags: int = 0, repeat: int = 0, unicode_ch: str = ""):
    kind = quartz.kCGEventKeyDown if down else quartz.kCGEventKeyUp
    ev = {
        quartz.kCGKeyboardEventKeycode: keycode,
        quartz.kCGKeyboardEventAutorepeat: repeat,
        "flags": flags,
        "unicode": unicode_ch,
    }
    return controller._event_tap_callback(None, kind, ev, None)


def _send_mac_flags(controller, quartz, keycode: int, flags: int):
    ev = {quartz.kCGKeyboardEventKeycode: keycode, "flags": flags}
    return controller._event_tap_callback(None, quartz.kCGEventFlagsChanged, ev, None)


def _drain_mac(controller) -> None:
    while not controller.outbound.empty():
        controller._process_outbound(controller.outbound.get_nowait())


def _run_layout_sync_scenarios(
    controller,
    quartz,
    control: ControlClient,
    mac_lang_backend,
    *,
    pc_id: bytes,
) -> list[dict[str, Any]]:
    from core import protocol

    results: list[dict[str, Any]] = []

    def record(name: str, passed: bool, **detail: Any) -> None:
        item = {"name": name, "passed": bool(passed), **detail}
        results.append(item)
        emit(event="scenario", **item)

    # 1. Focus arrival sync (EN -> RU)
    control.call("set_keyboard_sync", enabled=True)
    control.call("reset", language="en")
    assert wait_for(lambda: PC_ID in controller.links and controller.links[PC_ID].live(), 8.0), "link did not come up"
    assert wait_for(
        lambda: protocol.INPUT_LANGUAGE_CAPABILITY in controller.links[PC_ID].caps, 8.0
    ), "input_language capability not negotiated"

    mac_lang_backend.select_language("ru")
    controller._step(lambda owner: owner.go(pc_id))
    arrived = wait_for(lambda: controller.redirecting and control.call("state")["owner"] is not None, 5.0)
    switched_ru = wait_for(lambda: control.call("state")["current_language"] == "ru", 5.0)
    record(
        "L140_focus_arrival_sync_ru",
        arrived and switched_ru,
        arrived=arrived,
        pc_language=control.call("state")["current_language"],
    )

    # 2. Bare Fn toggle while driving PC (RU -> EN, then EN -> RU)
    control.call("reset", language="ru")
    _send_mac_flags(controller, quartz, MAC_KEY_FN, MAC_FLAG_FN)
    _send_mac_flags(controller, quartz, MAC_KEY_FN, 0)
    _drain_mac(controller)
    fn_en_mac = mac_lang_backend.current_language() == "en"
    fn_en_pc = wait_for(lambda: control.call("state")["current_language"] == "en", 5.0)
    _send_mac_flags(controller, quartz, MAC_KEY_FN, MAC_FLAG_FN)
    _send_mac_flags(controller, quartz, MAC_KEY_FN, 0)
    _drain_mac(controller)
    fn_ru_mac = mac_lang_backend.current_language() == "ru"
    fn_ru_pc = wait_for(lambda: control.call("state")["current_language"] == "ru", 5.0)
    record(
        "L140_mac_fn_toggle_roundtrip",
        fn_en_mac and fn_en_pc and fn_ru_mac and fn_ru_pc,
        fn_en_mac=fn_en_mac,
        fn_en_pc=fn_en_pc,
        fn_ru_mac=fn_ru_mac,
        fn_ru_pc=fn_ru_pc,
    )

    # 3. Bare Alt+Shift toggle while driving PC (RU -> EN) without leaking raw modifiers
    control.call("reset", language="ru")
    _send_mac_flags(controller, quartz, MAC_KEY_ALT, MAC_FLAG_ALT)
    _send_mac_flags(controller, quartz, MAC_KEY_SHIFT, MAC_FLAG_ALT | MAC_FLAG_SHIFT)
    _send_mac_flags(controller, quartz, MAC_KEY_SHIFT, MAC_FLAG_ALT)
    _send_mac_flags(controller, quartz, MAC_KEY_ALT, 0)
    _drain_mac(controller)
    chord_en_mac = mac_lang_backend.current_language() == "en"
    chord_en_pc = wait_for(lambda: control.call("state")["current_language"] == "en", 5.0)
    leaked_mods = [k for k in control.call("state")["keys"] if k["key"] in ("alt", "shift")]
    record(
        "L140_bare_alt_shift_toggle_without_modifier_leak",
        chord_en_mac and chord_en_pc and not leaked_mods,
        chord_en_mac=chord_en_mac,
        chord_en_pc=chord_en_pc,
        leaked_modifiers=leaked_mods,
    )

    # 4. Ordinary Alt+Tab chord passes through untouched
    control.call("reset", language="en")
    _send_mac_flags(controller, quartz, MAC_KEY_ALT, MAC_FLAG_ALT)
    _send_mac_key(controller, quartz, MAC_KEY_TAB, down=True, flags=MAC_FLAG_ALT)
    _send_mac_key(controller, quartz, MAC_KEY_TAB, down=False, flags=MAC_FLAG_ALT)
    _send_mac_flags(controller, quartz, MAC_KEY_ALT, 0)
    _drain_mac(controller)
    tab_seen = wait_for(lambda: any(k["key"] == "tab" and k["down"] for k in control.call("state")["keys"]), 5.0)
    still_en = mac_lang_backend.current_language() == "en" and control.call("state")["current_language"] == "en"
    record("L140_ordinary_alt_tab_passes_through", tab_seen and still_en, tab_seen=tab_seen, still_en=still_en)

    # 5. Asymmetric opt-in: PC disables keyboard_sync -> link renegotiates without input_language,
    #    and Mac Alt+Shift passes through instead of being swallowed.
    controller._return_local()
    wait_for(lambda: not controller.redirecting, 3.0)
    control.call("set_keyboard_sync", enabled=False)
    renegotiated_off = wait_for(
        lambda: PC_ID in controller.links
        and controller.links[PC_ID].live()
        and protocol.INPUT_LANGUAGE_CAPABILITY not in controller.links[PC_ID].caps,
        8.0,
    )
    control.call("reset", language="en")
    mac_lang_backend.select_language("en")
    controller._step(lambda owner: owner.go(pc_id))
    wait_for(lambda: controller.redirecting, 5.0)
    _send_mac_flags(controller, quartz, MAC_KEY_ALT, MAC_FLAG_ALT)
    _send_mac_flags(controller, quartz, MAC_KEY_SHIFT, MAC_FLAG_ALT | MAC_FLAG_SHIFT)
    _send_mac_flags(controller, quartz, MAC_KEY_SHIFT, MAC_FLAG_ALT)
    _send_mac_flags(controller, quartz, MAC_KEY_ALT, 0)
    _drain_mac(controller)
    forwarded_alt = wait_for(
        lambda: any(k["key"] == "alt" and k["down"] for k in control.call("state")["keys"]), 5.0
    )
    pc_unchanged = control.call("state")["current_language"] == "en"
    mac_unchanged = mac_lang_backend.current_language() == "en"
    record(
        "L140_asymmetric_opt_out_renegotiates_and_preserves_chord",
        renegotiated_off and forwarded_alt and pc_unchanged and mac_unchanged,
        renegotiated_off=renegotiated_off,
        forwarded_alt=forwarded_alt,
        pc_unchanged=pc_unchanged,
        mac_unchanged=mac_unchanged,
    )

    # Restore PC keyboard_sync=True and confirm renegotiation back on.
    controller._return_local()
    wait_for(lambda: not controller.redirecting, 3.0)
    control.call("set_keyboard_sync", enabled=True)
    renegotiated_on = wait_for(
        lambda: PC_ID in controller.links
        and controller.links[PC_ID].live()
        and protocol.INPUT_LANGUAGE_CAPABILITY in controller.links[PC_ID].caps,
        8.0,
    )
    record("L140_renegotiate_back_on", renegotiated_on, renegotiated_on=renegotiated_on)
    return results


def _run_triple_esc_scenarios(
    controller,
    quartz,
    clock,
    control: ControlClient,
    *,
    pc_id: bytes,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    escaped_peers: list[bytes] = []
    prev_cb = controller.on_escape_home
    controller.on_escape_home = lambda peer: escaped_peers.append(peer)

    def record(name: str, passed: bool, **detail: Any) -> None:
        item = {"name": name, "passed": bool(passed), **detail}
        results.append(item)
        emit(event="scenario", **item)

    def tap_esc(dt: float = 0.1, *, repeat: int = 0) -> tuple[bool, bool]:
        clock.value += dt
        down_res = _send_mac_key(controller, quartz, MAC_KEY_ESC, down=True, repeat=repeat)
        up_res = _send_mac_key(controller, quartz, MAC_KEY_ESC, down=False)
        _drain_mac(controller)
        return down_res is None, up_res is None

    try:
        # 1. Opt-in OFF: 3 rapid Esc presses stay on PC and forward all 3.
        controller.escape_home.set_enabled(False)
        control.call("reset")
        controller._step(lambda owner: owner.go(pc_id))
        assert wait_for(lambda: controller.redirecting and control.call("state")["owner"] is not None, 5.0)
        for _ in range(3):
            tap_esc(0.08)
        three_esc = wait_for(
            lambda: sum(1 for k in control.call("state")["keys"] if k["key"] == "escape" and k["down"]) == 3,
            5.0,
        )
        record(
            "L138_disabled_forwards_three_escapes",
            controller.redirecting and three_esc and not escaped_peers,
            redirecting=controller.redirecting,
            three_esc=three_esc,
        )

        # 2. Opt-in ON: 2 rapid Esc + intervening 'a' + Esc stays on PC; slow 3x Esc (>0.55s) stays on PC.
        controller.escape_home.set_enabled(True)
        control.call("reset")
        tap_esc(0.1)
        tap_esc(0.1)
        clock.value += 0.05
        _send_mac_key(controller, quartz, MAC_KEY_A, down=True, unicode_ch="a")
        _send_mac_key(controller, quartz, MAC_KEY_A, down=False, unicode_ch="a")
        _drain_mac(controller)
        tap_esc(0.1)
        interrupted_ok = controller.redirecting and not escaped_peers
        # Auto-repeat Esc must not count.
        tap_esc(0.08, repeat=1)
        tap_esc(0.08, repeat=1)
        repeat_ok = controller.redirecting and not escaped_peers
        # Slow gaps (> 0.50 s) must not trigger.
        tap_esc(0.65)
        tap_esc(0.65)
        tap_esc(0.65)
        slow_ok = controller.redirecting and not escaped_peers
        record(
            "L138_guards_interrupted_repeat_and_slow_escapes",
            interrupted_ok and repeat_ok and slow_ok,
            interrupted_ok=interrupted_ok,
            repeat_ok=repeat_ok,
            slow_ok=slow_ok,
        )

        # 3. Opt-in ON: 3 rapid fresh Esc presses bring input home, swallow 3rd Esc, release PC owner.
        control.call("reset")
        clock.value += 1.0  # ensure clean fresh run
        escaped_peers.clear()
        tap_esc(0.05)
        tap_esc(0.10)
        third_down_swallowed, third_up_swallowed = tap_esc(0.10)
        returned_mac = wait_for(lambda: not controller.redirecting and not controller.owner.away, 5.0)
        pc_released = wait_for(lambda: control.call("state")["owner"] is None, 5.0)
        esc_downs_on_pc = sum(1 for k in control.call("state")["keys"] if k["key"] == "escape" and k["down"])
        # Confirm a subsequent Esc at home passes straight through locally (not swallowed).
        local_esc = _send_mac_key(controller, quartz, MAC_KEY_ESC, down=True)
        local_not_swallowed = local_esc is not None
        record(
            "L138_triple_esc_returns_home_and_swallows_third",
            (
                third_down_swallowed
                and third_up_swallowed
                and returned_mac
                and pc_released
                and esc_downs_on_pc == 2
                and escaped_peers == [pc_id]
                and local_not_swallowed
            ),
            third_down_swallowed=third_down_swallowed,
            third_up_swallowed=third_up_swallowed,
            returned_mac=returned_mac,
            pc_released=pc_released,
            esc_downs_on_pc=esc_downs_on_pc,
            callback_count=len(escaped_peers),
            local_not_swallowed=local_not_swallowed,
        )
    finally:
        controller.on_escape_home = prev_cb
        controller._return_local()
        wait_for(lambda: not controller.redirecting, 3.0)
    return results


def run_mac(args: argparse.Namespace) -> int:
    if args.scenario == "setup":
        _setup_mac_store(args)
        return 0
    if args.scenario == "preflight":
        _mac_preflight(args)
        return 0

    _ensure_mac_paths()
    from unittest import mock

    import bridge_fakes
    import keyboard_layout
    import windows_input
    from bridge import KVMController, links_from_store
    from bridge_fakes import FakeClock, FakeQuartz, quiet_logger
    from core import protocol
    from core.return_edge import Rect
    from core.tests.responder_harness import FakeDesktop, FakeInjector
    from settings_store import SettingsStore

    if not args.pc_control:
        raise SystemExit("--pc-control HOST:PORT is required for live scenarios")
    ctrl_host, ctrl_port_s = args.pc_control.rsplit(":", 1)
    control = ControlClient(ctrl_host, int(ctrl_port_s))

    store_file = Path(args.store) / "settings.json"
    if not store_file.is_file():
        _setup_mac_store(args)

    reports_before = diagnostic_report_names()
    original_tis_lang: Optional[str] = None
    if args.native_tis:
        if sys.platform != "darwin":
            raise SystemExit("--native-tis requires macOS (darwin)")
        original_tis_lang = keyboard_layout.current_language()
        mac_lang_backend = keyboard_layout
        emit(event="mac_native_tis_baseline", current_language=original_tis_lang)
    else:
        mac_lang_backend = _StubLanguageBackend(initial="en")

    store = SettingsStore(store_file)
    cfg = store.load()
    book, identity = links_from_store(store, "1.6.4")
    clock = FakeClock()
    clipboard = bridge_fakes.FakeClipboard("j6 live")
    controller = KVMController(
        cfg,
        logger=quiet_logger(),
        quartz=FakeQuartz,
        clock=clock,
        desktop_bounds=lambda: MAC_BOUNDS,
        book=book,
        clipboard=clipboard,
        identity=identity,
    )
    left, top, right, bottom = MAC_BOUNDS
    desktop = FakeDesktop([Rect(left, top, right - left, bottom - top)], cursor=(800, 500))

    patches = []
    if not args.native_tis:
        patches.append(mock.patch.object(keyboard_layout, "current_language", side_effect=mac_lang_backend.current_language))
        patches.append(mock.patch.object(keyboard_layout, "select_language", side_effect=mac_lang_backend.select_language))

    for p in patches:
        p.start()

    mac_input = None
    results: list[dict[str, Any]] = []
    try:
        with mock.patch.multiple(
            windows_input,
            input_injector_mac=FakeInjector(),
            desktop_mac=desktop,
            clipboard_mac=clipboard,
        ):
            mac_input = windows_input.WindowsInput(controller, logger=quiet_logger())
        controller.start()
        pc_text = protocol.id_text(PC_ID)
        if not wait_for(lambda: pc_text in controller._peers_up, timeout=15.0):
            raise RuntimeError(f"Mac never linked to PC {args.pc}: {controller.connection_status}")
        emit(event="mac_linked", pc=args.pc, pc_id=pc_text)

        if args.scenario in ("layout-sync", "all"):
            results += _run_layout_sync_scenarios(
                controller, FakeQuartz, control, mac_lang_backend, pc_id=PC_ID
            )
        if args.scenario in ("triple-esc", "all"):
            results += _run_triple_esc_scenarios(
                controller, FakeQuartz, clock, control, pc_id=PC_ID
            )
    finally:
        controller.stop()
        if mac_input is not None:
            mac_input.server.stop()
        if args.native_tis and original_tis_lang in ("en", "ru"):
            restored = bool(keyboard_layout.select_language(original_tis_lang))
            emit(event="mac_tis_restored", target=original_tis_lang, ok=restored)
        for p in reversed(patches):
            p.stop()
        if args.shutdown_pc:
            try:
                control.call("shutdown")
            except Exception:
                pass

    time.sleep(2.0)
    reports_after = diagnostic_report_names()
    added = added_diagnostic_reports(reports_before, reports_after)
    verdict = summarise_results(results, added_reports=added)
    emit(event="summary", **verdict)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(verdict, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0 if verdict["passed"] else 1


OPERATOR_GUIDE = """\
Beamer 1.6.4 J6 — Paired Mac/PC live check guide (L140 layout sync + L138 triple-Esc)
======================================================================================

Prerequisites:
  - Both machines have Russian and English keyboard layouts installed in the OS.
  - Windows PC (192.0.2.10) is idle (no game running). Do not raise system volume.
  - Installed Beamer apps are paused or quit if running the scripted harness on the same pair,
    or use a separate port pair (24791 / 24792) as shown below.

Part 1 — Automated paired Mac/PC live check (native TIS + native Windows HKL):
  Step A (Mac — create isolated store and get synthetic MAC_ID):
    python3 -B tools/j6_keyboard_esc_live.py mac \\
      --store /tmp/j6-live-store --pc 192.0.2.10:24791 --scenario setup

  Step B (Windows PC — start receiver with real Windows HKL switching):
    win_app\\.venv\\Scripts\\python.exe -B tools\\j6_keyboard_esc_live.py pc \\
      --port 24791 --control-port 24792 --mac-id <MAC_ID> --mac-host <MAC_IP> \\
      --native-hkl --seconds 600

  Step C (Mac — run both L140 layout-sync and L138 triple-Esc scenarios with real TIS):
    TMPDIR=/private/tmp /usr/bin/python3 -B /path/to/beamer-appkit.py --wait 900 --timeout 240 -- \\
      <MAC_VENV_PYTHON> -B tools/j6_keyboard_esc_live.py mac \\
      --store /tmp/j6-live-store --pc 192.0.2.10:24791 --pc-control 192.0.2.10:24792 \\
      --native-tis --scenario all --shutdown-pc --output /tmp/j6-live-results.json

  Pass criteria:
    - JSON summary reports "passed": true, "failed": [], "added_diagnostic_reports": [].
    - Both macOS TIS and Windows HKL are restored to their original languages on exit.

Part 2 — Physical keyboard hands-on acceptance (installed Beamer builds, both directions):
  L140 (RU/EN keyboard layout sync):
    1. Turn on "Synchronise keyboard layouts" on both Mac and PC.
    2. Mac -> PC: cross to PC; verify PC layout matches Mac (RU/EN). Tap physical Fn on Mac ->
       both switch RU <-> EN; type Cyrillic/Latin punctuation. Press physical Alt+Shift ->
       both switch without leaking stray modifiers. Press Alt+Tab -> switches Windows apps.
    3. PC -> Mac: cross from PC to Mac; press physical Alt+Shift -> both switch RU <-> EN.
    4. Asymmetric opt-in: turn off layout sync on PC only; cross from Mac -> physical Alt+Shift
       reaches PC untouched (not swallowed by Mac).
    5. Missing layout alert: remove RU source on one side -> verify translated alert is shown
       without crashing or locking ownership.

  L138 (Triple-Esc come-home):
    1. On Mac, open Crossing -> Way home and turn on "Press Esc three times to return input".
    2. Cross from Mac onto PC. Tap physical Esc once, then twice -> stays on PC and Esc works
       in the PC app. Tap physical Esc three times within 0.5 s -> control returns immediately to
       Mac, 3rd Esc is not typed on PC, and the Mac pointer is visible and responsive on Mac.
    3. Turn the setting off -> three rapid physical Esc taps stay on PC.
"""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Paired Mac/PC live check for Beamer 1.6.4 J6 (L140 + L138)")
    sub = parser.add_subparsers(dest="role", required=True)

    pc = sub.add_parser("pc", help="Run the Windows PC receiver half")
    pc.add_argument("--bind", default="0.0.0.0", help="Bind address for control server (default 0.0.0.0)")
    pc.add_argument("--port", type=int, default=24791, help="Beamer responder TCP port (default 24791)")
    pc.add_argument("--control-port", type=int, default=24792, help="Control RPC TCP port (default 24792)")
    pc.add_argument("--mac-id", required=True, help="Synthetic Mac peer ID from `mac --scenario setup`")
    pc.add_argument("--mac-host", required=True, help="Mac LAN IP or hostname")
    pc.add_argument("--mac-port", type=int, default=24797, help="Mac synthetic responder port")
    pc.add_argument("--token", default=SYNTHETIC_TOKEN, help="Synthetic pairing token")
    pc.add_argument("--seconds", type=float, default=600.0, help="Auto-stop timeout in seconds")
    pc.add_argument("--initial-language", choices=("en", "ru"), default="en")
    sync_group = pc.add_mutually_exclusive_group()
    sync_group.add_argument("--keyboard-sync", dest="keyboard_sync", action="store_true", default=True)
    sync_group.add_argument("--no-keyboard-sync", dest="keyboard_sync", action="store_false")
    hkl_group = pc.add_mutually_exclusive_group()
    hkl_group.add_argument("--native-hkl", dest="native_hkl", action="store_true", default=False,
                           help="Use real Windows HKL switching via win_app/keyboard_language.py")
    hkl_group.add_argument("--stub-hkl", dest="native_hkl", action="store_false",
                           help="Use in-memory RU/EN stub backend (default)")

    mac = sub.add_parser("mac", help="Run the macOS sender/orchestrator half")
    mac.add_argument("--store", required=True, help="Isolated directory for synthetic Mac settings.json")
    mac.add_argument("--pc", required=True, help="PC responder HOST:PORT")
    mac.add_argument("--pc-control", help="PC control RPC HOST:PORT (required for live scenarios)")
    mac.add_argument("--mac-port", type=int, default=24797, help="Mac synthetic responder port")
    mac.add_argument("--token", default=SYNTHETIC_TOKEN, help="Synthetic pairing token")
    mac.add_argument("--scenario", choices=("setup", "preflight", "layout-sync", "triple-esc", "all"), required=True)
    mac.add_argument("--output", help="Write JSON summary verdict to this path")
    mac.add_argument("--shutdown-pc", action="store_true", help="Ask the PC control server to stop when done")
    tis_group = mac.add_mutually_exclusive_group()
    tis_group.add_argument("--native-tis", dest="native_tis", action="store_true", default=False,
                           help="Use real macOS TIS switching via mac_app/keyboard_layout.py")
    tis_group.add_argument("--stub-tis", dest="native_tis", action="store_false",
                           help="Use in-memory RU/EN stub backend (default)")

    sub.add_parser("guide", help="Print the two-machine operator guide and manual checklist")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.role == "guide":
        print(OPERATOR_GUIDE)
        return 0
    if args.role == "pc":
        return run_pc(args)
    return run_mac(args)


if __name__ == "__main__":
    raise SystemExit(main())
