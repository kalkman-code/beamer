"""Reuse portal acceptance against an owned virtual KWin and a private session bus.

Can be launched by ``tools/linux_native_checks.py --mode kde`` or directly inside a
nested KDE Plasma session (see ``tools/kde-testbed/nested-plasma.sh``) that sets
``WAYLAND_DISPLAY`` and ``KWIN_WAYLAND_NO_PERMISSION_CHECKS=1``.
"""

from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))


def ensure_proof_dir(environ=None):
    """Ensure BEAMER_PROOF_DIR exists and has its observer commands file."""
    env = os.environ if environ is None else environ
    existing = env.get("BEAMER_PROOF_DIR")
    if existing:
        proof_dir = Path(existing)
        proof_dir.mkdir(parents=True, exist_ok=True)
        (proof_dir / "commands").touch(exist_ok=True)
        return proof_dir, None
    temp = tempfile.TemporaryDirectory(prefix="beamer-kde-proof-")
    proof_dir = Path(temp.name)
    (proof_dir / "commands").touch(exist_ok=True)
    env["BEAMER_PROOF_DIR"] = str(proof_dir)
    return proof_dir, temp


def ensure_protocol_dir(proof_dir, environ=None, python_exe=sys.executable):
    """Locate or generate pywayland bindings for KWin's org_kde_kwin_fake_input."""
    env = os.environ if environ is None else environ
    configured = env.get("BEAMER_KDE_PROTOCOL_DIR")
    if configured:
        return Path(configured)
    prebuilt = TOOLS_DIR / "kde-testbed" / "pyproto"
    if (prebuilt / "fake_input.py").is_file():
        env["BEAMER_KDE_PROTOCOL_DIR"] = str(prebuilt)
        return prebuilt
    xml = TOOLS_DIR / "kde-testbed" / "fake-input.xml"
    if not xml.is_file():
        raise RuntimeError(f"KDE fake-input protocol XML not found: {xml}")
    target = Path(proof_dir) / "kde-protocol"
    target.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [python_exe, "-m", "pywayland.scanner", "-i", str(xml), "-o", str(target)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"pywayland.scanner failed for {xml}: {detail}")
    env["BEAMER_KDE_PROTOCOL_DIR"] = str(target)
    return target


def _load_wayland_proof(environ=None):
    ensure_proof_dir(environ)
    import wayland_proof as proof
    return proof


def _kde_answer_chords(chords, capture_answer):
    """Map GNOME dialog shortcuts in wayland_proof to KDE Plasma portal dialog keys.

    RemoteDesktop defaults to remembering; Tab/Space would untick it.
    InputCapture's separate dialog on Plasma 6.7+ needs its opt-in checkbox selected
    with Tab, Space, Return before Allow so a restore token is issued.
    """
    return [(15,), (57,), (28,)] if chords == capture_answer else [(28,)]


def build_kde_hand_class(proof_module):
    class KdeHand(proof_module.Hand):
        def __init__(self):
            protocol_dir = ensure_protocol_dir(proof_module.WORK)
            if str(protocol_dir) not in sys.path:
                sys.path.insert(0, str(protocol_dir))
            from pywayland.client import Display
            from fake_input import OrgKdeKwinFakeInput

            wayland_display = os.environ.get("WAYLAND_DISPLAY")
            if not wayland_display:
                raise RuntimeError("WAYLAND_DISPLAY is not set for KDE Wayland proof")
            self.display = Display(wayland_display)
            self.display.connect()
            self.input = None
            self._bound_version = 0
            self._closed = False
            registry = self.display.get_registry()

            def global_object(registry, ident, name, version):
                if name == "org_kde_kwin_fake_input":
                    self._bound_version = min(version, 6)
                    self.input = registry.bind(ident, OrgKdeKwinFakeInput, self._bound_version)

            registry.dispatcher["global"] = global_object
            self.display.roundtrip()
            self.display.roundtrip()
            if self.input is None:
                self.close()
                raise RuntimeError(
                    "KWin did not advertise org_kde_kwin_fake_input; start a virtual KWin "
                    "with KWIN_WAYLAND_NO_PERMISSION_CHECKS=1"
                )
            self.input.authenticate("Beamer isolated proof", "Only the job's virtual KWin")
            self._lock = threading.RLock()
            self.flush()

        def flush(self):
            self.display.flush()
            self.display.roundtrip()

        def close(self):
            if self._closed:
                return
            self._closed = True
            try:
                if self.input is not None and self._bound_version >= 5:
                    self.input.destroy()
                    self.display.flush()
            except Exception:
                pass
            try:
                self.display.disconnect()
            except Exception:
                pass

        def key(self, code, down):
            with self._lock:
                self.input.keyboard_key(code, int(down))
                self.flush()

        def move(self, dx, dy):
            with self._lock:
                self.input.pointer_motion(float(dx), float(dy))
                self.flush()

        def to(self, x, y):
            with self._lock:
                self.input.pointer_motion_absolute(float(x), float(y))
                self.flush()
            time.sleep(0.1)

        def button(self, code, down):
            with self._lock:
                self.input.button(code, int(down))
                self.flush()

        def wheel(self, steps):
            with self._lock:
                self.input.axis(0, float(steps * 10))
                self.flush()

        def answer_later(self, chords, delay=2.5, gap=0.8):
            answer = _kde_answer_chords(chords, proof_module.CAPTURE_ANSWER)
            return super().answer_later(answer, delay=delay, gap=gap)

    return KdeHand


def _input_capture_version():
    """Return the host InputCapture portal interface version, or None if unavailable."""
    try:
        import portal
        bus = portal.JeepneyBus()
        try:
            reply = bus.call(
                portal.OBJECT_PATH,
                "org.freedesktop.DBus.Properties",
                "Get",
                "ss",
                ("org.freedesktop.portal.InputCapture", "version"),
            )
            variant = reply[0]
            return int(variant[1]) if isinstance(variant, tuple) else int(variant)
        finally:
            bus.close()
    except Exception:
        return None


def proof_kde_extras(proof_module, hand, observer):
    """Run KDE-specific 1.6.4 portal checks beyond the shared GNOME proof suite.

    Covers:
    1. InputCapture v2 restore-token persistence (Plasma 6.7+).
    2. Complete-side barrier placement with selected-stretch (PartEdge) filtering.
    3. caps_case (inject_cased_key) typing sender case while local Caps Lock is on.
    """
    import inject_portal
    import portal
    from core import return_edge

    # 1. InputCapture v2 persistence check.
    capture_version = _input_capture_version()
    capture_token = portal.TokenStore("input-capture").read()
    if capture_version is not None and capture_version >= 2:
        proof_module.check(
            "KDE InputCapture v2 permission is remembered",
            capture_token != "",
            f"version={capture_version} token empty after Tab/Space/Return",
        )
    else:
        proof_module.note(
            f"InputCapture portal version is {capture_version}; v2 restore token check skipped"
        )

    # 2. Complete-side barrier + PartEdge selected-stretch filtering on KDE.
    sender = proof_module.Sender()
    selected_top_third = [return_edge.PartEdge("right", {"start"})]
    hooks, ok, _homes, seen_failures = proof_module.start_capture(
        hand, sender, observer, models=selected_top_third
    )
    try:
        proof_module.check(
            "KDE places a complete-side barrier for a selected-third PartEdge",
            ok and hooks._whole_edges and hooks._walls == {1: "right"},
            f"ok={ok} whole_edges={getattr(hooks, '_whole_edges', None)} "
            f"walls={getattr(hooks, '_walls', None)} failures={seen_failures}",
        )
        if ok:
            # Push outside the selected top third (y=700 on 1280x800): must stay local.
            proof_module.push_to_edge(hand, y=700)
            time.sleep(0.3)
            proof_module.check(
                "KDE releases a push outside the selected PartEdge stretch",
                not sender.away and not hooks.holding,
                f"away={sender.away} holding={hooks.holding} pushed={sender.pushed}",
            )
            sender.pushed = 0
            # Push inside the selected top third (y=120): must cross.
            proof_module.push_to_edge(hand, y=120)
            crossed = proof_module.wait(lambda: sender.away and hooks.holding)
            proof_module.check(
                "KDE crosses on a push inside the selected PartEdge stretch",
                crossed,
                f"away={sender.away} holding={hooks.holding} pushed={sender.pushed}",
            )
    finally:
        hooks.stop()
        sender.away = False

    # 3. caps_case (inject_cased_key) while local Caps Lock is active.
    inject_portal._remote = None
    remote = inject_portal.remote()
    remote.start()
    up = proof_module.wait(
        lambda: remote.ready.is_set() and remote.layout is not None and remote._input_ready(),
        timeout=5,
    )
    proof_module.check(
        "RemoteDesktop restores without a prompt before KDE caps_case check",
        up,
        f"ready={remote.ready.is_set()}",
    )
    if not up:
        inject_portal.stop()
        return
    try:
        observer.mark()
        inject_portal.inject_key("caps_lock", True)
        inject_portal.inject_key("caps_lock", False)
        proof_module.wait(lambda: ("Caps_Lock", False) in observer.keys(), timeout=2)
        observer.mark()
        inject_portal.inject_cased_key("a", True, "a")
        inject_portal.inject_cased_key("a", False, "a")
        inject_portal.inject_cased_key("B", True, "b")
        inject_portal.inject_cased_key("B", False, "b")
        typed = proof_module.wait(
            lambda: ("a", True) in observer.keys() and ("B", True) in observer.keys(),
            timeout=3,
        )
        letters = [(name, down) for name, down in observer.keys() if name in ("a", "A", "b", "B")]
        proof_module.check(
            "caps_case types sender letter case on KDE regardless of local Caps Lock",
            typed and letters == [("a", True), ("a", False), ("B", True), ("B", False)],
            str(observer.keys()),
        )
    finally:
        try:
            inject_portal.inject_key("caps_lock", True)
            inject_portal.inject_key("caps_lock", False)
            time.sleep(0.2)
        except Exception:
            pass
        inject_portal.stop()


def run():
    with ExitStack() as stack:
        proof_dir, temp_dir = ensure_proof_dir()
        if temp_dir is not None:
            stack.callback(temp_dir.cleanup)
        ensure_protocol_dir(proof_dir)
        proof = _load_wayland_proof()
        KdeHand = build_kde_hand_class(proof)
        proof.Hand = KdeHand
        proof.register_proof_identity()

        layout = os.environ.get("BEAMER_MONITOR_LAYOUT", "single")
        if layout != "single":
            proof.note(
                "KDE two-monitor automated proof inherits wayland_proof's Mutter cancel "
                "shortcut check; run attended KDE multi-monitor checks per "
                "docs/linux-physical-acceptance-1.6.4.md"
            )

        extra_hand = None
        extra_observer = None
        try:
            proof.main()
            if layout == "single":
                extra_hand = KdeHand()
                extra_observer = proof.Observer()
                extra_observer.launch()
                proof_kde_extras(proof, extra_hand, extra_observer)
        except Exception as error:
            proof.check("KDE native portal proof completes", False, str(error))
        finally:
            if extra_observer is not None:
                extra_observer.close()
            if extra_hand is not None:
                extra_hand.close()

        print(f"{len(proof.failures)} failed" if proof.failures else "all passed", flush=True)
        return min(len(proof.failures), 100)


if __name__ == "__main__":
    code = run()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)
