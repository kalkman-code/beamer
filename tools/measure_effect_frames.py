#!/usr/bin/env python3
"""Per-frame CPU cost of every crossing style, through each platform's native replay.

Each case plays the real `core.effects.Player` timeline (push, crossing, arrival) at a display
refresh and times, per active frame, pen generation plus replay into a transparent backing the
size the overlay would use (Core Graphics on macOS, QPainter on Qt). The result is CPU only:
it is not GPU, compositor or present evidence. It never opens a window and reads no settings.

    python tools/measure_effect_frames.py --output out.json [--scale 2] [--refresh 120]
        [--styles glow,beam] [--scenarios edge,corner,notch,switch] [--palettes default,1,8]
        [--appearance dark,light] [--reduced] [--frames 120]

A row passes when its total p95 is within design_policy.WORK_SECONDS, its peak backings in one frame (two
copies each, as the overlays reserve them: on macOS one per overlapping group of Pens, grown and held as the panels are) is within design_policy.SURFACE_BYTES and its player goes idle. The row also replays the
totals through design_policy.FrameBudget and reports the rate it settles on.
"""

import argparse
import json
import math
import os
import platform
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
DARWIN = sys.platform == "darwin"
sys.path[:0] = [str(ROOT / ("mac_app" if DARWIN else "win_app")), str(ROOT)]
if not DARWIN:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import design_policy, effects  # noqa: E402

from core import custom_colours  # noqa: E402

_EIGHT = ["#58c8f0", "#6fe0b0", "#e8d24a", "#f08a4a", "#f05e8a", "#a673ec", "#4a6cf0", "#d0d0d0"]
# "custom1" and "custom8" carry an angle, which sends Glow and Beam down their sampled-gradient path.
PALETTES = {
    "default": ["#58c8f0", "#a673ec", "#f05e8a"],
    "custom1": custom_colours.Palette(["#58c8f0"], 45),
    "custom8": custom_colours.Palette(_EIGHT, 45),
    "1": ["#58c8f0"],
    "8": ["#58c8f0", "#6fe0b0", "#e8d24a", "#f08a4a", "#f05e8a", "#a673ec", "#4a6cf0", "#d0d0d0"],
}
NOTCH = {"x": 0.0, "y": 0.0, "w": 185.0, "h": 32.0, "r": 10.0}


class Surface:
    """A transparent backing at `scale`, drawn in desktop points after translating by -origin."""

    def __init__(self, width, height, scale, origin):
        self.width, self.height = math.ceil(width * scale), math.ceil(height * scale)
        if DARWIN:
            import Quartz as cg
            from effects_overlay import replay
            self.cg, self.replay_fn = cg, replay
            self.data = bytearray(self.width * self.height * 4)
            self.ctx = cg.CGBitmapContextCreate(
                self.data, self.width, self.height, 8, self.width * 4,
                cg.CGColorSpaceCreateWithName(cg.kCGColorSpaceSRGB),
                cg.kCGImageAlphaPremultipliedLast | cg.kCGBitmapByteOrder32Big)
            cg.CGContextTranslateCTM(self.ctx, 0, self.height)
            cg.CGContextScaleCTM(self.ctx, scale, -scale)
            cg.CGContextTranslateCTM(self.ctx, -origin[0], -origin[1])
        else:
            from PySide6.QtGui import QImage, QPainter
            from effect_overlay import replay
            self.replay_fn = replay
            self.image = QImage(self.width, self.height, QImage.Format.Format_RGBA8888_Premultiplied)
            self.image.fill(0)
            self.painter = QPainter(self.image)
            self.painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            self.painter.scale(scale, scale)
            self.painter.translate(-origin[0], -origin[1])

    def draw(self, pens):
        if DARWIN:
            self.replay_fn(self.cg, self.ctx, pens)
        else:
            self.replay_fn(self.painter, pens)

    def close(self):
        if not DARWIN:
            self.painter.end()


CPU = []


def percentile(values, fraction):
    values = sorted(values)
    return values[max(0, math.ceil(len(values) * fraction) - 1)] if values else 0.0


def union(pens, desk):
    boxes = []
    for pen in pens:
        if pen.bounds is None:
            continue
        box = pen.bounds
        clip = getattr(pen, "clip", None)
        if clip is not None:
            box = (max(box[0], clip[0]), max(box[1], clip[1]), min(box[2], clip[2]), min(box[3], clip[3]))
        boxes.append(box)
    if not boxes:
        return None
    x0 = max(0, math.floor(min(b[0] for b in boxes)))
    y0 = max(0, math.floor(min(b[1] for b in boxes)))
    x1 = min(desk[0], math.ceil(max(b[2] for b in boxes)))
    y1 = min(desk[1], math.ceil(max(b[3] for b in boxes)))
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def backings(pens, desk, held):
    """(box, pens) for each backing the live overlay allocates. On macOS that is EffectsOverlay's own
    panel_extents over padded boxes, with its grown, held panels (`held` carries them from frame to
    frame of one crossing); on Qt one box round every Pen."""
    if not DARWIN:
        box = union(pens, desk)
        return [(box, pens)] if box else []
    from effects_overlay import EffectsOverlay, padded, panel_extents
    drawn = [pen for pen in pens if pen.bounds is not None]
    extents, members = panel_extents([padded(pen, EffectsOverlay.PAD) for pen in drawn],
                                     [(0.0, 0.0, desk[0], desk[1])], held, EffectsOverlay.GROW)
    held.clear()
    held.update(extents)
    return [(extents[key], [drawn[i] for i in members[key]]) for key in extents]


def scenario_events(name, desk, os_name):
    w, h = desk
    if name == "corner":
        region = {"kind": "corner", "edge": "right", "corner": "top_right", "x": w - 8.0, "y": 0.0, "w": 8.0, "h": 8.0}
        return region, (w - 1.0, 0.0), (2.0, 4.0), "left"
    if name == "notch":
        notch = dict(NOTCH, x=(w - NOTCH["w"]) / 2.0)
        region = {"kind": "notch", "edge": "top", "x": notch["x"], "y": 0.0, "w": notch["w"], "h": 1.0}
        return region, (w / 2.0, 0.0), (w / 2.0 + 10.0, h - 2.0), "bottom"
    region = {"kind": "edge", "edge": "right", "x": w - 1.0, "y": 0.0, "w": 1.0, "h": h}
    return region, (w - 1.0, h * 0.45), (2.0, h * 0.45), "left"


SWITCH_ONLY = ("locator",) + tuple(effects.SWITCH_ONLY_EFFECT_IDS)


def effect_for(style):
    if style == "locator":
        return effects.LOCATOR
    return effects.effect(style) if style in effects.SWITCH_ONLY_EFFECT_IDS else effects.preview_effect(style)


def measure(style, scenario, palette, scale, refresh, desk, os_name, dark, reduced, min_frames):
    fx = effect_for(style)
    if fx is None:
        raise SystemExit("unknown style " + style)
    colours = PALETTES[palette]
    notch = dict(NOTCH, x=(desk[0] - NOTCH["w"]) / 2.0) if scenario == "notch" else None
    step = 1.0 / refresh
    gen, replay, total, pens_n, ops_n, surfaces = [], [], [], [], [], []
    global CPU
    CPU = []
    peak_bytes = 0
    ended_clean = True
    cycles = 0
    while len(total) < min_frames and cycles < 40:
        cycles += 1
        player = effects.Player()
        held = {}
        now = 0.0
        if scenario == "switch":
            player.switched(now - effects.SWITCH_SETTLE_S - 0.01, (desk[0] / 2, desk[1] / 2), "left", fx=fx)
        else:
            region, at, land, edge = scenario_events(scenario, desk, os_name)
            ramp = int(0.4 * refresh)
            for index in range(ramp):
                player.push(now, "edge" if scenario != "notch" else "notch", region, at, (index + 1) / ramp)
                frame_time = time.perf_counter()
                pens = player.frames(now, fx, (desk[0], desk[1], os_name), colours, reduced, dark, notch)
                _record(pens, desk, scale, frame_time, gen, replay, total, pens_n, ops_n, surfaces, held)
                now += step
            player.cross(now)
            player.arrive(now, "edge", land, edge)
        while True:
            started = time.perf_counter()
            pens = player.frames(now, fx, (desk[0], desk[1], os_name), colours, reduced, dark, notch)
            if pens:
                _record(pens, desk, scale, started, gen, replay, total, pens_n, ops_n, surfaces, held)
            elif not player.busy:
                break
            now += step
            if now > 8.0:
                ended_clean = False
                break
    for frame_surfaces in surfaces:
        peak_bytes = max(peak_bytes, sum(design_policy.surface_bytes(width, height, scale, 2)
                                         for width, height in frame_surfaces))
    budget = design_policy.FrameBudget()
    budget.bind(refresh, (scenario, style))
    changes = []
    for seconds in total:
        if budget.observe(seconds):
            changes.append(budget.rate)
    p95 = percentile(total, 0.95)
    rate = budget.rate
    return {
        "style": style, "scenario": scenario, "palette": palette, "scale": scale, "refresh": refresh,
        "dark": dark, "reduced": reduced, "frames": len(total),
        "gen_p95_ms": round(percentile(gen, 0.95) * 1000, 3),
        "replay_p95_ms": round(percentile(replay, 0.95) * 1000, 3),
        "replay_thread_cpu_p95_ms": round(percentile(CPU, 0.95) * 1000, 3),
        "total_p50_ms": round(percentile(total, 0.5) * 1000, 3),
        "total_p95_ms": round(p95 * 1000, 3),
        "total_max_ms": round(max(total) * 1000, 3) if total else 0.0,
        "max_pens": max(pens_n, default=0), "max_ops": max(ops_n, default=0),
        "peak_surface_mib": round(peak_bytes / 1048576, 2),
        "surface_ok": peak_bytes <= design_policy.SURFACE_BYTES,
        "within_8ms": p95 <= design_policy.WORK_SECONDS,
        "policy_rate_after": rate, "policy_downgrades": changes,
        "delivered_hz": min(refresh, rate) if rate else 0,
        "idle_stops": ended_clean,
    }


def _record(pens, desk, scale, started, gen, replay, total, pens_n, ops_n, surfaces, held):
    generated = time.perf_counter()
    cpu_began = time.thread_time()
    frame_surfaces = []
    replayed = 0.0
    for box, own in backings(pens, desk, held):
        surface = Surface(box[2] - box[0], box[3] - box[1], scale, (box[0], box[1]))
        try:
            began = time.perf_counter()
            surface.draw(own)
            replayed += time.perf_counter() - began
        finally:
            surface.close()
        frame_surfaces.append((box[2] - box[0], box[3] - box[1]))
    if not frame_surfaces:
        return
    CPU.append(time.thread_time() - cpu_began)
    gen.append(generated - started)
    replay.append(replayed)
    total.append(generated - started + replayed)
    pens_n.append(len(pens))
    ops_n.append(sum(len(pen.ops) for pen in pens))
    surfaces.append(frame_surfaces)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scale", type=float, default=2.0 if DARWIN else 1.0)
    parser.add_argument("--refresh", type=int, default=60)
    parser.add_argument("--desk", default="", help="WxH in points; default is the 3456x2168 Mac or 1920x1080 PC divided by scale")
    parser.add_argument("--styles", default="")
    parser.add_argument("--scenarios", default="edge,corner,notch,switch" if DARWIN else "edge,corner,switch")
    parser.add_argument("--palettes", default="default")
    parser.add_argument("--appearance", default="dark")
    parser.add_argument("--reduced", action="store_true")
    parser.add_argument("--frames", type=int, default=120)
    args = parser.parse_args()
    if args.desk:
        desk = tuple(float(v) for v in args.desk.split("x"))
    else:
        base = (3456.0, 2168.0) if DARWIN else (1920.0, 1080.0)
        desk = (base[0] / args.scale, base[1] / args.scale)
    if not DARWIN:
        from PySide6.QtGui import QGuiApplication
        app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841
    styles = [s for s in args.styles.split(",") if s] or ["glow", "beam"] + [
        e for e in effects.EFFECT_IDS if e not in ("glow", "beam")]
    # win_app/effect_overlay.py draws edge and corner only, never a notch.
    scenarios = [s for s in args.scenarios.split(",") if DARWIN or s != "notch"]
    rows = []
    for appearance in args.appearance.split(","):
        for palette in args.palettes.split(","):
            for scenario in scenarios:
                for style in (SWITCH_ONLY + tuple(styles) if scenario == "switch" and not args.styles else styles):
                    if scenario in ("switch", "notch") and style in ("glow", "beam"):
                        continue  # a switch shows the locator ring, and the notch plays its own style
                    rows.append(measure(style, scenario, palette, args.scale, args.refresh, desk,
                                        "mac" if DARWIN else "windows", appearance == "dark",
                                        args.reduced, args.frames))
    report = {"host": platform.platform(), "python": sys.version.split()[0], "desk_points": desk,
              "load_average": os.getloadavg() if hasattr(os, "getloadavg") else None,
              "note": "CPU incl. native replay, offscreen backing; not GPU or present evidence",
              "rows": rows}
    args.output.write_text(json.dumps(report, indent=1))
    fails = [r for r in rows if not (r["within_8ms"] and r["surface_ok"] and r["idle_stops"] and r["frames"] >= args.frames)]
    print(f"rows={len(rows)} fails={len(fails)}")
    for row in sorted(rows, key=lambda r: -r["total_p95_ms"])[:12]:
        print(f"{row['style']:>16} {row['scenario']:<7} {row['palette']:<7} p95={row['total_p95_ms']:>7} ms "
              f"max={row['total_max_ms']:>7} ops={row['max_ops']:>5} mib={row['peak_surface_mib']:>6} "
              f"rate->{row['policy_rate_after']}")
    for row in fails:
        print("FAIL", row["style"], row["scenario"], row["palette"], row["total_p95_ms"], row["peak_surface_mib"],
              row["idle_stops"], row["frames"])
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
