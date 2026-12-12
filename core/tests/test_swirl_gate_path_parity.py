"""The notch portal is the side vortex itself, its eye widened to sit inside the hardware."""
import math
from types import SimpleNamespace
import unittest

from core import effects, fx_swirl_gate


def state(method, phase, fraction, reduced=False, width=200):
    return effects.state(460, 180, "mac", method, [fx_swirl_gate.SIGNATURE],
        notch={"x": 230 - width / 2, "y": 0, "w": width, "h": 32, "r": 10},
        point=effects.point(230, 0), edge="top", pressure=fraction,
        region=SimpleNamespace(kind=method, edge="top", corner=None),
        since=None if phase == "charge" else fraction * (.72 if phase == "arrive" else .48),
        reduced=reduced, tick=None, dark=True)


def ops(s, phase):
    pen = effects.Pen()
    fx = fx_swirl_gate.EFFECTS[0]
    (fx.arrive if phase == "arrive" else fx.depart)(pen, s)
    return pen.ops


def fills(s, phase):
    return [op for op in ops(s, phase) if op[0] == "fill"]


def squash_of(s, phase, fraction, reduced):
    if reduced:
        return .8
    if phase == "arrive":
        return .82 + .08 * math.sin(s.since * 23)
    return .76 - .13 * (fraction if phase == "charge" else 1)


def side_radius(path, squash):
    # The side field samples whole periods of both ripples, so mean radius is exact.
    return sum(math.hypot(p[1] - 230, p[2] / squash) for p in path[:72]) / 72


def notch_hole(side_path, phase, squash, reduced):
    """The side's eye radius, or the notch's own where it differs: on arrival the hardware is
    the eye, so the notch keeps the departure's proportion instead of the pointer's aperture."""
    hole = [p[1] - 230 for p in side_path if p[0] == "M"][1]
    if phase == "arrive":
        return 10 if reduced else min(side_radius(side_path, squash) * .4, 29 / squash)
    return hole


def hardware_point(x, y, n, hole, squash, ring):
    """Where a side-vortex point (top edge at x=230) lands round the notch `n`, for a ring
    `ring` points deep from eye to rim."""
    x, y = x - 230, y / squash
    r, a = math.hypot(x, y), math.atan2(y, x)
    d = r - hole
    hidden = min(fx_swirl_gate.HIDDEN, ring / 2)
    wide = n.w / 2 * min(1, ring / fx_swirl_gate.RING_WRAP)
    eye_x, eye_y = min(n.w / 2, wide) * fx_swirl_gate.EYE, n.h * fx_swirl_gate.EYE
    reach, d = min(1, max(0, d) / hidden), max(0, d - hidden) * ring / (ring - hidden)
    c, s = math.cos(a), math.sin(a)
    k = 2 / (2 + (fx_swirl_gate.CORNER - 2) * reach)
    return (n.x + n.w / 2 + math.copysign(abs(c) ** k, c) * (eye_x + (wide - eye_x) * reach) + c * d,
            math.copysign(abs(s) ** k, s) * (eye_y + (n.h - eye_y) * reach) + s * d * squash)


class SwirlGatePathParityTests(unittest.TestCase):
    def test_every_notch_frame_is_the_side_vortex_mapped_round_the_hardware(self):
        for width in (185, 200):
            for reduced in (False, True):
                for phase in ("charge", "depart", "arrive"):
                    for frame in range(13):
                        fraction = frame / 12
                        with self.subTest(width=width, reduced=reduced, phase=phase, frame=frame):
                            side, notch = state("edge", phase, fraction, reduced, width), state("notch", phase, fraction, reduced, width)
                            a, b = ops(side, phase), ops(notch, phase)
                            squash = squash_of(side, phase, fraction, reduced)
                            self.assertEqual([op[0] for op in a], [op[0] for op in b],
                                             "the notch must keep the side's fills and contours")
                            if not a:
                                continue
                            self.assertEqual(len([op for op in a if op[0] == "fill"]), 5)
                            squash = squash_of(side, phase, fraction, reduced)
                            hole = notch_hole(a[0][1], phase, squash, reduced)
                            radius = side_radius(a[0][1], squash)
                            fade = min(1, (radius - hole) / (2 * fx_swirl_gate.HIDDEN)) ** 2
                            for side_op, notch_op in zip(a, b):
                                self.assertEqual(side_op[2], notch_op[2])
                                self.assertAlmostEqual(notch_op[3], side_op[3] * fade, places=6)
                                self.assertEqual(side_op[4:], notch_op[4:])
                            # The field's outer edge: every side sample has its notch counterpart.
                            outer_side, outer_notch = a[0][1][:73], b[0][1][:145:2]
                            self.assertEqual(len(outer_side), len(outer_notch))
                            for sp, np in zip(outer_side, outer_notch):
                                expected = hardware_point(*sp[1:], notch.notch, hole, squash, radius - hole)
                                for actual, wanted in zip(np[1:], expected):
                                    self.assertAlmostEqual(actual, wanted, places=5)
                            # Each curl: the side's samples from its eye outwards and back, with the
                            # notch's own winding. An arrival's curls start at the notch's own
                            # eye, so only their winding and colour are the side's there.
                            if hole != notch_hole(a[0][1], "depart", squash, reduced):
                                continue
                            for side_op, notch_op in zip(a[2:], b[2:]):
                                if side_op[0] != "fill":
                                    continue
                                samples = list(zip(side_op[1][:33], [j / 32 for j in range(33)]))
                                samples += list(zip(side_op[1][33:66], [j / 32 for j in range(32, -1, -1)]))
                                arm_notch = notch_op[1][:65:2] + notch_op[1][65:130:2]
                                for (sp, v), np in zip(samples, arm_notch):
                                    x, y = sp[1] - 230, sp[2] / squash
                                    r = math.hypot(x, y)
                                    angle = math.atan2(y, x) - fx_swirl_gate.winding(v, False) + fx_swirl_gate.winding(v, True)
                                    expected = hardware_point(230 + math.cos(angle) * r,
                                                              math.sin(angle) * r * squash,
                                                              notch.notch, hole, squash, radius - hole)
                                    for actual, wanted in zip(np[1:], expected):
                                        self.assertAlmostEqual(actual, wanted, places=5)

    def test_the_eye_and_its_contour_stay_hidden_inside_the_hardware(self):
        for width in (185, 200):
            for reduced in (False, True):
                for phase in ("charge", "depart", "arrive"):
                    for frame in range(13):
                        with self.subTest(width=width, reduced=reduced, phase=phase, frame=frame):
                            s = state("notch", phase, frame / 12, reduced, width)
                            found = fills(s, phase)
                            if not found:
                                continue
                            field = found[0][1]
                            eye = field[[i for i, p in enumerate(field) if p[0] == "M"][1]:]
                            n = s.notch
                            # Wide enough to keep the ink contour's 4.8-point stroke inside too.
                            for p in eye:
                                if len(p) == 3:
                                    self.assertLess(abs(p[1] - (n.x + n.w / 2)), n.w / 2 - 2.4)
                                    self.assertLess(p[2], n.h - 2.4)

    def test_a_ring_too_thin_to_read_as_a_portal_has_faded_rather_than_tracing_the_notch(self):
        for width in (185, 200):
            for phase in ("charge", "depart", "arrive"):
                for frame in range(1, 25):
                    with self.subTest(width=width, phase=phase, frame=frame):
                        s = state("notch", phase, frame / 24, False, width)
                        found = fills(s, phase)
                        if not found:
                            continue
                        n, field = s.notch, found[0][1]
                        outer = [p for p in field[:145] if len(p) == 3 and p[2] > 0]
                        # How far the ring reaches past the hardware below it.
                        below = max(p[2] for p in outer if abs(p[1] - (n.x + n.w / 2)) < n.w / 2 - n.r) - n.h
                        if below < 6:
                            self.assertLess(found[0][3], .5, below)


if __name__ == "__main__":
    unittest.main()
