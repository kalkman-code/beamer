"""Bounded offscreen Qt qualification; uses synthetic settings and never a native pointer backend."""

import argparse
import hashlib
import json
import statistics
import subprocess
import sys
import time
import zipfile
import zlib
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "win_app"), str(ROOT / "win_app/tests"), str(ROOT)]


def references():
    from core.tests import render_effect_parity as parity

    parity.SCALE = 2.0
    path = ROOT / "mac_app/tests/fixtures/effects_parity/qt_reference_frames.zip"
    with zipfile.ZipFile(path) as archive:
        old = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(old["manifest.json"])
    manifest = [row for row in manifest if row["effect"] != "dissolve"]
    additions = {}
    direction, _effect, pack = next(row for row in parity.catalogue() if row[1] == "dissolve")
    for dark in (True, False):
        mode = "dark" if dark else "light"
        width, height, rgba = parity.frame("dissolve", pack, 1.78, dark=dark)
        name = f"dissolve-{mode}-push85.rgba.z"
        additions[name] = zlib.compress(rgba, 6)
        manifest.append(dict(set=direction, effect="dissolve", pack=pack,
                             mode=mode, stage="push85", frame=name))
        print(json.dumps(dict(frame=name, width=width, height=height,
                              rgba_sha256=hashlib.sha256(rgba).hexdigest())))
    temporary = path.with_suffix(".tmp")
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in old.items():
            if name != "manifest.json" and name not in additions:
                archive.writestr(name, data)
        for name, data in additions.items():
            archive.writestr(name, data)
        archive.writestr("manifest.json", json.dumps(manifest, indent=2) + "\n")
    with zipfile.ZipFile(temporary) as archive:
        for name, data in old.items():
            if name != "manifest.json" and name not in additions:
                if archive.read(name) != data:
                    raise ValueError(f"Incumbent reference changed: {name}")
    temporary.replace(path)
    preserved = len(set(old) - {"manifest.json"} - set(additions))
    print(f"Preserved {preserved} incumbent frame entries; wrote two Dissolve references")


def paint_intervals():
    from PySide6.QtTest import QTest
    from test_design_tiles import DesignLibraryTest
    import app_config
    import effect_previews

    fixture = DesignLibraryTest()
    fixture.setUp()
    try:
        window = fixture.window
        window.resize(900, 720)
        fixture.settle()
        preview = window.effect_preview
        for style in ("dissolve", "shadow_handoff"):
            window._audition_effect(style)
            fixture.settle()
            starts, costs = [], []
            original = preview._paint_still

            def measured(*args, **kwargs):
                started = time.perf_counter()
                result = original(*args, **kwargs)
                starts.append(started)
                costs.append((time.perf_counter() - started) * 1000)
                return result

            # Force fresh active frames through the actual QWidget paintEvent/QPainter path.
            preview.playing_since = time.monotonic()
            preview._frame_budget.reset()
            with mock.patch.object(effect_previews, "system_reduced_motion", return_value=False), \
                    mock.patch.object(preview, "_paint_still", side_effect=measured):
                for _ in range(90):
                    preview.update()
                    QTest.qWait(16)
            preview.playing_since = None
            if len(starts) < 20:
                raise RuntimeError(f"Too few actual QWidget paints for {style}: {len(starts)}")
            intervals = [(b - a) * 1000 for a, b in zip(starts, starts[1:])]
            ordered = sorted(intervals)
            print(json.dumps(dict(style=style, paints=len(starts),
                paired_synthetic_peers=len(app_config.load_settings(window.config_path)["peers"]),
                widget=[preview.width(), preview.height()],
                paint_interval_median_ms=round(statistics.median(intervals), 3),
                paint_interval_p95_ms=round(ordered[round((len(ordered) - 1) * .95)], 3),
                paint_interval_max_ms=round(max(intervals), 3),
                paint_cost_median_ms=round(statistics.median(costs), 3),
                paint_cost_max_ms=round(max(costs), 3))))
    finally:
        fixture.tearDown()


def modules(selected=None):
    failures = []
    selected = selected or ("test_dissolve", "test_effect_preview_timeline", "test_effect_overlay",
                   "test_design_tiles", "test_style_tiles", "test_effect_fires",
                   "test_effect_layouts", "test_tile_resize_qt", "core.tests.test_design_presets",
                   "test_cursor_dissolve_overlay", "test_design_resource_policy",
                   "test_dissolve_capture", "core.tests.test_cursor_dissolve",
                   "core.tests.test_mac_cursor_dissolve_contract", "core.tests.test_fx_dissolve",
                   "core.tests.test_style_previews", "core.tests.test_design_policy",
                   "test_desktop_x11", "test_effect_overlay_x11",
                   "test_hide_pointer_setting", "test_cursor_overlay")
    for module in selected:
        print(f"MODULE {module}", flush=True)
        result = subprocess.run([sys.executable, str(ROOT / "scripts/ui_audit/guarded_tests.py"),
                                 "-v", module], cwd=ROOT / "win_app", check=False)
        print(f"RESULT {module} exit={result.returncode}", flush=True)
        if result.returncode:
            failures.append(module)
    if failures:
        raise SystemExit(f"Failed modules: {', '.join(failures)}")


def captured_paint():
    from core import cursor_dissolve, effects
    from core.tests.render_effect_parity import Bitmap

    pixels = bytes(value for y in range(32) for x in range(32)
                   for value in ((255, 255, 255, 255) if x <= y // 2 else (0, 0, 0, 0)))
    snapshot = cursor_dissolve.Snapshot(32, 32, pixels)
    state = effects.state(800, 600, "windows", "edge", ("#55d8f4",),
                          point=effects.point(400, 300), edge="right", since=.03,
                          pressure=1, tick=None, cursor_snapshot=snapshot)
    samples = []
    for _ in range(100):
        bitmap = Bitmap(800, 600, scale=1, transparent=True)
        started = time.perf_counter()
        pen = effects.draw(effects.effect("dissolve"), "depart", state)
        bitmap.draw([pen])
        samples.append((time.perf_counter() - started) * 1000)
        bitmap.close()
    print(json.dumps(dict(captured_rgba_size=[32, 32], phase="departure", since=.03,
                         frames=len(samples), path_count=len(pen.ops),
                         first_frame_ms=round(samples[0], 3),
                         generation_plus_qimage_replay_median_ms=round(statistics.median(samples), 3),
                         generation_plus_qimage_replay_p95_ms=round(sorted(samples)[94], 3),
                         generation_plus_qimage_replay_max_ms=round(max(samples), 3))))


def cursor_visibility(when):
    if sys.platform != "win32":
        return
    import ctypes
    from cursor_overlay import CURSORINFO, user32

    info = CURSORINFO()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetCursorInfo(ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    print(json.dumps(dict(read_only_native_cursor=when, flags=info.flags,
                          visible=bool(info.flags & 1))), flush=True)
    if when == "before":
        from desktop_win import capture_pointer
        snapshot = capture_pointer()
        print(json.dumps(dict(read_only_native_capture=(None if snapshot is None else dict(
            width=snapshot.width, height=snapshot.height, hotspot=snapshot.hotspot,
            scale=snapshot.scale, nonzero_alpha_pixels=sum(
                bool(value) for value in snapshot.rgba[3::4]))))), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("references", "paint-intervals", "captured-paint",
                                         "modules", "rechecks", "all"))
    args = parser.parse_args()
    if args.mode == "references":
        references()
    elif args.mode == "paint-intervals":
        paint_intervals()
    elif args.mode == "captured-paint":
        captured_paint()
    elif args.mode == "modules":
        modules()
    elif args.mode == "rechecks":
        modules(("test_design_tiles.DesignLibraryTest.test_dissolve_click_saves_the_crossing_choice_and_updates_its_preview",
                 "test_design_resource_policy", "test_cursor_overlay", "test_i18n_pages",
                 "test_dissolve_capture"))
    else:
        cursor_visibility("before")
        failed = []
        for mode in ("references", "paint-intervals", "captured-paint", "modules"):
            print(f"MODE {mode}", flush=True)
            result = subprocess.run([sys.executable, __file__, mode], check=False)
            print(f"MODE RESULT {mode} exit={result.returncode}", flush=True)
            if result.returncode:
                failed.append(mode)
        cursor_visibility("after")
        if failed:
            raise SystemExit(f"Failed qualification modes: {', '.join(failed)}")
