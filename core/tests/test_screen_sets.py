
import copy
import json
import random
import unittest

from core import crossing_state, profiles, protocol, screen_sets, screen_sizes, settings_sync, ways
from core.physical_displays import MeasuredRect

PC, MAC, THIRD = (protocol.id_text(bytes([number]) * 16) for number in (1, 2, 3))
LG, ROG, SPARE = "win:lg", "win:rog", "win:spare"


def rect(x, y, w, h, sid="", mm=(0, 0)):
    return MeasuredRect(x, y, w, h, mm[0], mm[1], w, h, sid)


def screens(measured):
    result = {}
    for key, item in measured.items():
        result[key] = dict(x=item.x, y=item.y, w=item.width, h=item.height,
                           pixel_w=item.pixel_width, pixel_h=item.pixel_height)
        if item.stable_id:
            result[key]["stable_id"] = item.stable_id
        if item.mm_width:
            result[key].update(mm_w=item.mm_width, mm_h=item.mm_height)
    return result


def tile(x, y, w, h, displays=None, **extra):
    return dict(x=x, y=y, w=w, h=h, displays=displays or {"0": dict(x=0, y=0, w=1728, h=1117)}, **extra)


def desk(layout, own=PC):
    peers = [{"id": ident, "name": ident[-2:], "port": 24820, "linked": True, "send": True,
              "allow_drive": True, "side": ""} for ident in layout if ident != own]
    raw = {"machine_id": own, "name": "own", "peers": peers, "zones": [],
           "layout": copy.deepcopy(layout), "layout_set_at": 100, "layout_by": own}
    loaded, _ = profiles.before_load(raw, now=100)
    return profiles.after_load(loaded, platform="windows", now=100, capable=set(layout))[0]


def frames(settings, machine=PC):
    return {frame["display"]: frame for frame in ways._display_frames(settings["layout"][machine])}


def routes(settings):
    return {(zone["peer"], zone.get("display"), zone["side"]) for zone in settings["zones"]
            if zone.get("side") and zone.get("kind") in ("edge", "part")}


BOTH = {"0": rect(0, 0, 3840, 2160, LG), "1": rect(3840, 0, 3440, 1440, ROG)}
ONLY_LG = {"0": rect(0, 0, 3840, 2160, LG)}
ONLY_ROG = {"0": rect(0, 0, 3440, 1440, ROG)}


def straddled():
    own = tile(0, 0, 364, 108, screens(BOTH), display_offsets={"1": dict(x=150, y=10)})
    return desk({PC: own, MAC: tile(192, 5, 150, 97)})


class Case(unittest.TestCase):
    now = 200

    def change(self, settings, measured, capable=(PC, MAC, THIRD)):
        self.now += 1
        out = crossing_state.displays_changed(settings, platform="windows", own_displays=measured,
                                              now=self.now, capable=set(capable) & set(settings["layout"]))
        self.assertTrue(out["accepted"])
        self.assertFalse(ways.screens_overlap(out["settings"]["layout"]), out["settings"]["layout"])
        return out["settings"]


class UnplugAndReplug(Case):
    def test_unplugging_leaves_the_remaining_screen_where_it_was(self):
        for left, key, side in ((ONLY_LG, "0", "right"), (ONLY_ROG, "1", "left")):
            with self.subTest(left=left):
                start = straddled()
                self.assertEqual(routes(start), {(MAC, "0", "right"), (MAC, "1", "left")})
                was = frames(start)[key]
                after = self.change(start, left)
                now = frames(after)["0"]
                for axis in ("x", "y", "w", "h"):
                    self.assertAlmostEqual(now[axis], was[axis], delta=1)
                self.assertEqual(after["layout"][MAC]["x"], start["layout"][MAC]["x"])
                self.assertEqual(routes(after), {(MAC, "0", side)})

    def test_replugging_restores_the_arrangement_of_that_set(self):
        start = straddled()
        for alone in (ONLY_LG, ONLY_ROG):
            with self.subTest(alone=alone):
                back = self.change(self.change(start, alone), BOTH)
                self.assertEqual(back["layout"], start["layout"])
                self.assertEqual(back["zones"], start["zones"])

    def test_each_set_keeps_its_own_arrangement(self):
        single = self.change(straddled(), ONLY_LG)
        layout = copy.deepcopy(single["layout"])
        layout[MAC].update(x=layout[PC]["x"] + 20, y=layout[PC]["y"] + layout[PC]["h"])
        out = crossing_state.drop(single, layout, MAC, platform="windows", capable={PC, MAC}, live=None,
                                  gone=None, now=250, snap_radius=0)
        self.assertTrue(out["accepted"])
        moved = out["settings"]
        again = self.change(self.change(moved, BOTH), ONLY_LG)
        self.assertEqual(again["layout"], moved["layout"])
        self.assertEqual(routes(again), {(MAC, "0", "bottom")})

    def test_a_set_comes_back_when_windows_numbers_the_screens_the_other_way(self):
        start = straddled()
        swapped = {"1": BOTH["0"], "0": BOTH["1"]}
        back = self.change(self.change(start, ONLY_LG), swapped)
        was, now = frames(start), frames(back)
        for old, new in (("0", "1"), ("1", "0")):
            for axis in ("x", "y", "w", "h"):
                self.assertAlmostEqual(now[new][axis], was[old][axis], delta=1)
        self.assertEqual(routes(back), {(MAC, "1", "right"), (MAC, "0", "left")})

    def test_a_computer_beside_the_unplugged_screen_moves_to_the_same_side_of_the_one_left(self):
        start = desk({PC: tile(0, 0, 364, 108, screens(BOTH)), MAC: tile(364, 0, 150, 97),
                      THIRD: tile(514, 0, 150, 97)})
        self.assertEqual(routes(start), {(MAC, "1", "right")})
        after = self.change(start, ONLY_LG)
        self.assertEqual(routes(after), {(MAC, "0", "right")})
        self.assertEqual(ways._rect_contact(after["layout"][MAC], after["layout"][THIRD])[0], "right")

    def test_two_computers_side_by_side_on_the_unplugged_screen_both_stay_linked(self):
        stacked = {"0": rect(0, 0, 1080, 1920, SPARE), "1": rect(0, 1920, 5120, 1440, LG)}
        start = desk({PC: tile(307, 0, 205, 135, screens(stacked)), MAC: tile(195, -46, 112, 91),
                      THIRD: tile(307, -91, 158, 91)})
        self.assertEqual({(peer, side) for peer, _display, side in routes(start)}, {(MAC, "left"), (THIRD, "top")})
        after = self.change(start, {"0": rect(0, 0, 5120, 1440, LG)})
        self.assertEqual(routes(after), {(MAC, "0", "left"), (THIRD, "0", "top")})

    def test_plugging_in_an_unknown_screen_moves_the_computer_past_it(self):
        start = desk({PC: tile(0, 0, 192, 108, screens(ONLY_LG)), MAC: tile(192, 5, 150, 97)})
        after = self.change(start, BOTH)
        self.assertEqual(routes(after), {(MAC, "1", "right")})
        first, second = frames(after)["0"], frames(after)["1"]
        self.assertAlmostEqual(first["x"] + first["w"], second["x"], delta=0.5)

    def test_computers_on_every_side_never_overlap_when_screens_come_and_go(self):
        three = {**BOTH, "2": rect(0, 2160, 1920, 1080, SPARE)}
        layout = {PC: tile(0, 0, 364, 162, screens(three)), MAC: tile(364, 0, 150, 97), THIRD: tile(-150, 100, 150, 97)}
        start = desk(layout)
        held = start
        for measured in (ONLY_LG, BOTH, {"0": three["2"]}, three, ONLY_ROG, BOTH, three):
            held = self.change(held, measured)
            self.assertEqual({peer for peer, _display, _side in routes(held)}, {MAC, THIRD})
        self.assertEqual(held["layout"], start["layout"])

    def test_the_memory_stays_on_this_computer_and_survives_a_save(self):
        start = straddled()
        single = json.loads(json.dumps(self.change(start, ONLY_LG)))
        loaded, _ = profiles.before_load(single, now=260)
        loaded, _ = profiles.after_load(loaded, platform="windows", now=260, capable={PC, MAC})
        self.assertEqual(self.change(loaded, BOTH)["layout"], start["layout"])
        self.assertIn(crossing_state.SCREEN_MEMORY, loaded)
        sent = json.dumps([profiles.desk_message(loaded, [path for path, _ in profiles._paths(loaded["crossing_desk"])]),
                           loaded["layout"]])
        self.assertNotIn(crossing_state.SCREEN_MEMORY, sent)
        self.assertNotIn("arrangements", sent)

    def test_the_memory_is_bounded(self):
        held = straddled()
        for number in range(40):
            held = self.change(held, {"0": rect(0, 0, 1920, 1080, "win:%d" % number)})
        self.assertLessEqual(len(held[crossing_state.SCREEN_MEMORY]["arrangements"]), crossing_state.MAX_ARRANGEMENTS)

    def test_a_damaged_memory_is_ignored(self):
        for damaged in (None, 7, [], {"arrangements": "x", "locks": 3},
                        {"arrangements": [None, {"screens": [LG]}, {"profile": "desk", "screens": [LG], "layout": {PC: 3}}]}):
            with self.subTest(damaged=damaged):
                start = straddled()
                start[crossing_state.SCREEN_MEMORY] = damaged
                self.assertEqual(routes(self.change(start, ONLY_LG)), {(MAC, "0", "right")})

    def test_a_picture_from_before_the_unplug_does_not_put_the_screens_back(self):
        start = straddled()
        single = self.change(start, ONLY_LG)
        stale = dict(set_at=900, by=MAC, tiles=copy.deepcopy(start["layout"]))
        out = crossing_state.receive_picture(single, stale, source=MAC, platform="windows", capable={PC, MAC},
                                             live=None, gone=None, own_displays=ONLY_LG, now=901)
        self.assertTrue(out["send_picture"])
        self.assertFalse(ways.screens_overlap(out["settings"]["layout"]))
        self.assertEqual(routes(out["settings"]), {(MAC, "0", "right")})

    def test_a_map_with_the_old_screens_reaches_a_computer_that_holds_no_map(self):
        start = straddled()
        for held in ({}, {MAC: start["layout"][MAC]}):
            with self.subTest(held=list(held)):
                settings = copy.deepcopy(start)
                settings.update(layout=copy.deepcopy(held), layout_set_at=0)
                state = dict(set_at=900, by=MAC, tiles=copy.deepcopy(start["layout"]))
                out = crossing_state.receive_picture(settings, state, source=MAC, platform="windows",
                                                     capable={PC, MAC}, live=None, gone=None,
                                                     own_displays=ONLY_LG, now=901)
                self.assertTrue(out["accepted"])
                self.assertEqual(routes(out["settings"]), {(MAC, "0", "right")})

    def test_an_older_computer_can_read_the_arrangement(self):
        single = self.change(straddled(), ONLY_LG)
        envelope = dict(on=False, set_at=0, by=PC,
                        layout=dict(set_at=single["layout_set_at"], by=PC, tiles=single["layout"]))
        self.assertEqual(settings_sync.read_layout_state(envelope, now=300)["tiles"], single["layout"])
        for item in single["layout"].values():
            self.assertLessEqual(set(item), {"x", "y", "w", "h", "name", "displays", "display_offsets",
                                             "display_picture", screen_sizes.MAP_FRAMES})


class EveryComputerStaysInReach(Case):

    wide = {"0": rect(0, 0, 3440, 1440, ROG), "1": rect(1520, 1440, 1920, 1080, SPARE)}
    pair = {"0": rect(0, 0, 1920, 1080, LG), "1": rect(1920, 0, 1920, 1080, ROG)}

    def crossing(self, settings):
        return {peer for peer, _display, _side in routes(settings)}

    def pick(self, settings, peer, *thirds):
        settings = copy.deepcopy(settings)
        ways._entry(settings, peer)["ways"]["thirds"] = list(thirds)
        return crossing_state._compile(settings, "windows", capable=set(settings["layout"]), now=150)["settings"]

    def test_a_computer_left_across_the_join_of_two_thirds_still_crosses(self):
        start = desk({PC: tile(0, 0, 344, 252, screens(self.wide)), MAC: tile(92, 144, 60, 40)})
        self.assertIn((MAC, "1", "left"), routes(start))
        after = self.change(start, {"0": self.wide["0"]})
        self.assertEqual(routes(after), {(MAC, "0", "bottom")})

    def test_a_computer_limited_to_part_of_an_edge_moves_to_that_part(self):
        start = self.pick(desk({PC: tile(0, 0, 344, 252, screens(self.wide)), MAC: tile(42, 155, 110, 90)}),
                          MAC, "start", "middle")
        self.assertEqual(routes(start), {(MAC, "1", "left")})
        after = self.change(start, {"0": rect(0, 0, 3440, 1440, ROG)})
        self.assertEqual(self.crossing(after), {MAC})
        self.assertEqual(ways._entry(after, MAC)["ways"]["thirds"], ["start", "middle"])

    def test_a_screen_that_shrinks_away_from_a_computer_does_not_lose_it(self):
        placed = {"0": rect(0, 0, 3840, 2160, LG), "1": rect(3840, 720, 5120, 1440, ROG)}
        start = desk({PC: tile(0, 0, 896, 216, screens(placed), display_offsets={"1": dict(x=0, y=1)}),
                      MAC: tile(384, 43, 45, 30), THIRD: tile(429, 43, 45, 30)})
        self.assertEqual(self.crossing(start), {MAC, THIRD})
        after = self.change(start, {"0": rect(0, 0, 1920, 1080, LG), "1": placed["1"]})
        self.assertEqual(self.crossing(after), {MAC, THIRD})

    def test_a_small_computer_crosses_a_much_wider_screen(self):
        start = desk({PC: tile(0, 0, 344, 252, screens(self.wide)), MAC: tile(152, 252, 45, 30)})
        self.assertEqual(routes(start), {(MAC, "1", "bottom")})
        after = self.change(start, {"0": self.wide["0"]})
        self.assertEqual(routes(after), {(MAC, "0", "bottom")})
        zone, = (zone for zone in after["zones"] if zone["peer"] == MAC)
        self.assertEqual(zone["target_span"], [0.0, 1.0])

    def test_a_computer_whose_place_another_takes_finds_a_free_one(self):
        start = desk({PC: tile(0, 0, 400, 112, screens(self.pair)), MAC: tile(0, -90, 190, 90),
                      THIRD: tile(210, -90, 190, 90)})
        self.assertEqual(routes(start), {(MAC, "0", "top"), (THIRD, "1", "top")})
        for kept in ("0", "1"):
            with self.subTest(kept=kept):
                after = self.change(start, {"0": self.pair[kept]})
                self.assertEqual(self.crossing(after), {MAC, THIRD})

    def test_more_computers_than_an_edge_can_serve_spread_to_another_side(self):
        others = [protocol.id_text(bytes([number]) * 16) for number in range(2, 8)]
        left = {"0": rect(0, 0, 3440, 1440, ROG), "1": rect(3440, -760, 2560, 1440, LG)}
        places = ((304, 122), (344, 220), (299, 92), (560, 220), (-45, 266), (384, 220))
        start = desk({PC: tile(0, 76, 600, 220, screens(left)),
                      **{peer: tile(x, y, 40, 30) for peer, (x, y) in zip(others, places)}})
        was = self.crossing(start)
        self.assertGreaterEqual(len(was), 4)
        after = self.change(start, {"0": left["1"]}, capable=(PC, *others))
        self.assertLessEqual(was, self.crossing(after))

    def test_a_computer_behind_one_that_moves_goes_with_it(self):
        start = self.pick(desk({PC: tile(0, 0, 344, 252, screens(self.wide)), MAC: tile(42, 155, 110, 90),
                                THIRD: tile(-48, 155, 90, 90)}), MAC, "start", "middle")
        self.assertEqual(self.crossing(start), {MAC})
        after = self.change(start, {"0": self.wide["0"]})
        self.assertEqual(self.crossing(after), {MAC})
        self.assertIsNotNone(ways._rect_contact(after["layout"][MAC], after["layout"][THIRD]))

    def test_a_computer_beside_another_when_a_screen_changes_shape_keeps_its_crossing(self):
        start = desk({PC: tile(0, 0, 192, 108, screens(ONLY_LG)), MAC: tile(192, -70, 90, 90),
                      THIRD: tile(192, 20, 90, 60)})
        self.assertEqual(self.crossing(start), {MAC, THIRD})
        after = self.change(start, {"0": rect(0, 0, 2160, 3840, LG)})
        self.assertEqual(self.crossing(after), {MAC, THIRD})

    def test_a_computer_the_user_left_apart_is_not_moved(self):
        start = desk({PC: tile(0, 0, 344, 252, screens(self.wide)), MAC: tile(152, 252, 45, 30),
                      THIRD: tile(600, 0, 90, 60)})
        self.assertEqual(self.crossing(start), {MAC})
        after = self.change(start, {"0": self.wide["0"]})
        self.assertEqual({axis: after["layout"][THIRD][axis] for axis in "xy"}, dict(x=600, y=0))


class ComputersOnAnotherVersion(Case):

    BIG = {"0": rect(0, 0, 5120, 1440, ROG, (1190, 340)), "1": rect(5120, 0, 1920, 1080, LG, (527, 296))}

    def matched(self):
        start = desk({PC: tile(0, 0, 352, 72, screens(self.BIG)), MAC: tile(352, 0, 150, 97, {
            "0": dict(x=0, y=0, w=1728, h=1117, mm_w=344, mm_h=223)})})
        out = crossing_state.match_real_sizes(start, platform="windows", capable={PC, MAC}, live=None, gone=None, now=150)
        self.assertTrue(out["accepted"], out["reason"])
        self.assertIn("display_picture", out["settings"]["layout"][PC])
        return out["settings"]

    def arrive(self, settings, sent, own):
        state = dict(set_at=sent["layout_set_at"], by=sent["layout_by"], tiles=copy.deepcopy(sent["layout"]))
        displays = {key: MeasuredRect(item["x"], item["y"], item["w"], item["h"], item.get("mm_w", 0), item.get("mm_h", 0),
                                      item.get("pixel_w", item["w"]), item.get("pixel_h", item["h"]), item.get("stable_id", ""))
                    for key, item in settings["layout"][own]["displays"].items()}
        return crossing_state.receive_picture(settings, state, source=PC if own == MAC else MAC, platform="windows",
                                              capable={PC, MAC}, live=None, gone=None, own_displays=displays, now=900)

    def test_a_new_shape_replaces_the_matched_size_the_other_computer_holds(self):
        start = self.matched()
        for changed in ({"0": rect(0, 0, 3840, 2160, ROG), "1": rect(3840, 0, 1920, 1080, LG)},
                        {"0": self.BIG["0"]}, {"0": self.BIG["1"]}):
            with self.subTest(changed=changed):
                after = self.change(start, changed)
                there = copy.deepcopy(start)
                there["machine_id"] = MAC
                there["peers"][0]["id"] = PC
                held = self.arrive(there, after, MAC)["settings"]
                self.assertEqual(frames(held), frames(after))

    def test_a_matched_size_missing_from_an_arriving_map_is_sent_back(self):
        start = self.matched()
        sent = copy.deepcopy(start)
        sent["layout"][PC].pop("display_picture")
        sent.update(layout_set_at=800, layout_by=MAC)
        out = self.arrive(start, sent, PC)
        self.assertTrue(out["send_picture"])
        self.assertGreater(out["settings"]["layout_set_at"], 800)
        self.assertIn("display_picture", out["settings"]["layout"][PC])


class ScreensThatChangeAndChangeBack(Case):

    PAIR = {"0": rect(0, 0, 3840, 2160, LG), "1": rect(3840, 0, 2560, 1440, ROG)}
    SMALL = {"0": rect(0, 0, 1024, 768, LG), "1": rect(1024, 0, 2560, 1440, ROG)}
    TURNED = {"0": rect(0, 0, 2160, 3840, LG), "1": rect(2160, 0, 2560, 1440, ROG)}
    STACKED = {"0": rect(0, 0, 3840, 2160, LG), "1": rect(0, 2160, 2560, 1440, ROG)}

    def start(self):
        return desk({PC: tile(0, 0, 320, 108, screens(self.PAIR)), MAC: tile(320, -20, 86, 56),
                     THIRD: tile(-86, 30, 86, 100)})

    def test_the_map_returns_after_a_passing_change_of_shape(self):
        for passing in (self.SMALL, self.TURNED, self.STACKED):
            for steps in ((passing,), (ONLY_LG, passing), (passing, ONLY_ROG, passing), (self.STACKED, passing)):
                with self.subTest(steps=steps):
                    start = held = self.start()
                    for measured in (*steps, self.PAIR):
                        held = json.loads(json.dumps(self.change(held, measured)))
                    self.assertEqual(held["layout"], start["layout"])
                    self.assertEqual(held["zones"], start["zones"])

    def test_the_map_returns_when_the_screens_come_back_without_their_ids_first(self):
        start = self.start()
        nameless = {key: rect(item.x, item.y, item.width, item.height) for key, item in self.PAIR.items()}
        held = start
        for measured in (ONLY_LG, nameless, self.PAIR):
            held = self.change(held, measured)
        self.assertEqual(held["layout"], start["layout"])

    def moved(self, settings, peer, **place):
        layout = copy.deepcopy(settings["layout"])
        layout[peer].update(place)
        out = crossing_state.drop(settings, layout, peer, platform="windows", capable={PC, MAC, THIRD}, live=None,
                                  gone=None, now=250, snap_radius=0)
        self.assertTrue(out["accepted"])
        return out["settings"]

    def test_a_computer_moved_while_the_shape_was_different_stays_moved(self):
        small = self.change(self.start(), self.SMALL)
        own = small["layout"][PC]
        moved = self.moved(small, MAC, x=own["x"] + 5, y=own["y"] - small["layout"][MAC]["h"])
        self.assertEqual({side for peer, _display, side in routes(moved) if peer == MAC}, {"top"})
        back = self.change(moved, self.PAIR)
        self.assertEqual({side for peer, _display, side in routes(back) if peer == MAC}, {"top"})

    def test_a_move_made_after_the_return_is_kept_next_time(self):
        back = self.change(self.change(self.start(), self.SMALL), self.PAIR)
        moved = self.moved(back, MAC, x=20, y=back["layout"][PC]["y"] - 56)
        again = self.change(self.change(moved, self.SMALL), self.PAIR)
        self.assertEqual(again["layout"], moved["layout"])


class ShapeFollowsResolution(Case):
    def aspect(self, settings, display="0"):
        frame = frames(settings)[display]
        return frame["w"] / frame["h"]

    def test_a_new_resolution_reshapes_the_screen_and_keeps_its_neighbours(self):
        start = desk({PC: tile(0, 0, 113, 47, screens(ONLY_ROG)), MAC: tile(113, 0, 90, 47),
                      THIRD: tile(-90, 0, 90, 47)})
        after = self.change(start, {"0": rect(0, 0, 3840, 2160, ROG)})
        self.assertAlmostEqual(self.aspect(after), 16 / 9, delta=0.03)
        self.assertEqual(routes(after), {(MAC, "0", "right"), (THIRD, "0", "left")})

    def test_the_same_screens_at_another_scale_leave_the_map_alone(self):
        for factor in (0.5, 12):
            for start in (straddled(), self.change(straddled(), ONLY_LG)):
                with self.subTest(factor=factor, screens=len(start["layout"][PC]["displays"])):
                    now = {key: rect(*(round(value * factor) for value in (item["x"], item["y"], item["w"], item["h"])),
                                     item["stable_id"]) for key, item in start["layout"][PC]["displays"].items()}
                    after = self.change(start, now)
                    for key, frame in frames(start).items():
                        for axis in ("x", "y", "w", "h"):
                            self.assertAlmostEqual(frames(after)[key][axis], frame[axis], delta=1)
                    self.assertEqual(frames(after, MAC), frames(start, MAC))
                    self.assertEqual(routes(after), routes(start))

    def test_a_different_screen_in_the_same_place_takes_its_own_shape(self):
        start = desk({PC: tile(0, 0, 113, 47, screens(ONLY_ROG)), MAC: tile(113, 0, 90, 47)})
        after = self.change(start, ONLY_LG)
        self.assertAlmostEqual(self.aspect(after), 16 / 9, delta=0.03)
        self.assertEqual(routes(after), {(MAC, "0", "right")})

    def test_a_matched_or_typed_size_does_not_hold_the_old_shape(self):
        old = {"0": rect(0, 0, 3440, 1440, ROG, (800, 335))}
        matched = desk({PC: tile(0, 0, 267, 112, screens(old), display_picture={"0": dict(x=0, y=0, w=800, h=335)}),
                        MAC: tile(267, 0, 90, 47)})
        typed = desk({PC: tile(0, 0, 113, 47, screens(old), display_map_frames={
            "0": dict(x=0, y=0, w=1, h=1, scale=47 / 1440 / 113, auto=False, pixels=[3440, 1440])}),
            MAC: tile(113, 0, 90, 47)})
        for start in (matched, typed):
            with self.subTest(start=start["layout"][PC]):
                after = self.change(start, {"0": rect(0, 0, 3840, 2160, LG)})
                self.assertAlmostEqual(self.aspect(after), 16 / 9, delta=0.03)
                self.assertEqual(routes(after), {(MAC, "0", "right")})

    def test_turning_a_screen_and_back_returns_the_map(self):
        start = desk({PC: tile(0, 0, 192, 108, screens(ONLY_LG)), MAC: tile(192, 10, 90, 60)})
        turned = self.change(start, {"0": rect(0, 0, 2160, 3840, LG)})
        self.assertAlmostEqual(self.aspect(turned), 9 / 16, delta=0.03)
        self.assertEqual(routes(turned), {(MAC, "0", "right")})
        self.assertEqual(self.change(turned, ONLY_LG)["layout"], start["layout"])

    def test_one_of_two_screens_changing_leaves_the_other_alone(self):
        start = straddled()
        changed = {"0": rect(0, 0, 1920, 1080, LG), "1": rect(1920, 0, 3440, 1440, ROG)}
        after = self.change(start, changed)
        self.assertAlmostEqual(self.aspect(after, "0"), 16 / 9, delta=0.03)
        self.assertAlmostEqual(self.aspect(after, "1"), 3440 / 1440, delta=0.03)
        self.assertEqual(routes(after), {(MAC, "0", "right"), (MAC, "1", "left")})

    def test_remembered_arrangement_takes_a_resolution_changed_while_away(self):
        single = self.change(straddled(), ONLY_LG)
        changed = {"0": BOTH["0"], "1": rect(3840, 0, 1920, 1080, ROG)}
        back = self.change(single, changed)
        self.assertAlmostEqual(self.aspect(back, "1"), 16 / 9, delta=0.03)
        self.assertEqual(routes(back), {(MAC, "0", "right"), (MAC, "1", "left")})


class LocksFollowTheScreen(Case):
    def lock(self, settings, display, value=True):
        return crossing_state.set_screen_lock(settings, PC, display, value, platform="windows", now=150)["settings"]

    def test_a_lock_follows_its_screen_when_the_numbers_swap(self):
        locked = self.lock(straddled(), "0")
        swapped = {"1": BOTH["0"], "0": BOTH["1"]}
        out = crossing_state.displays_changed(locked, platform="windows", own_displays=swapped, now=210,
                                              capable={PC, MAC})
        self.assertTrue(profiles.screen_locked(out["settings"], PC, "1"))
        self.assertFalse(profiles.screen_locked(out["settings"], PC, "0"))
        pid = profiles.active_id(out["settings"])
        self.assertIn(("lock", pid, PC, "0"), out["send_desk"])
        self.assertIn(("lock", pid, PC, "1"), out["send_desk"])

    def test_a_lock_waits_for_its_screen_to_come_back(self):
        locked = self.lock(straddled(), "0")
        alone = self.change(locked, ONLY_ROG)
        self.assertFalse(profiles.screen_locked(alone, PC, "0"))
        back = self.change(alone, BOTH)
        self.assertTrue(profiles.screen_locked(back, PC, "0"))
        self.assertFalse(profiles.screen_locked(back, PC, "1"))

    def test_unlocking_is_remembered_too(self):
        alone = self.change(self.lock(straddled(), "1"), ONLY_ROG)
        self.assertTrue(profiles.screen_locked(alone, PC, "0"))
        back = self.change(self.lock(alone, "0", False), BOTH)
        self.assertFalse(profiles.screen_locked(back, PC, "1"))

    def test_a_lock_from_before_screens_had_ids_stays_on_its_number(self):
        start = desk({PC: tile(0, 0, 192, 108, {"0": dict(x=0, y=0, w=3840, h=2160)}), MAC: tile(192, 0, 90, 60)})
        after = self.change(self.lock(start, "0"), ONLY_LG)
        self.assertTrue(profiles.screen_locked(after, PC, "0"))

    def test_the_old_whole_map_lock_still_covers_a_new_screen(self):
        start = desk({PC: tile(0, 0, 192, 108, screens(ONLY_LG)), MAC: tile(192, 0, 90, 60)})
        start["crossing_map_locked"] = True
        after = self.change(start, BOTH)
        self.assertTrue(profiles.screen_locked(after, PC, "0"))
        self.assertTrue(profiles.screen_locked(after, PC, "1"))

    def test_locks_in_every_profile_follow(self):
        locked = self.lock(straddled(), "0")
        first = profiles.active_id(locked)
        made = crossing_state.new_profile(locked, "Other", platform="windows", now=160)["settings"]
        second = next(pid for pid in made["crossing_desk"]["profiles"] if pid != first)
        alone = self.change(made, ONLY_ROG)
        for pid in (first, second):
            self.assertFalse(profiles.screen_locked(alone, PC, "0", pid))


class Computer:
    def __init__(self, own, layout, measured, older=False):
        self.own, self.measured, self.older = own, measured, older
        self.settings = desk(layout, own)
        self.settings["layout_by"] = PC
        self.inbox = {peer: [] for peer in layout if peer != own}

    def reach(self):
        return {zone["peer"] for zone in self.settings["zones"] if zone.get("kind") in ("edge", "part")}

    def places(self):
        return {peer: {key: value for key, value in tile.items() if key != "name"}
                for peer, tile in self.settings["layout"].items()}

    def handle(self, now, state=None, source=None):
        held = copy.deepcopy(self.settings)
        if self.older:
            if state is not None:
                held.update(layout=copy.deepcopy(state["tiles"]), layout_set_at=state["set_at"], layout_by=state["by"])
            changed = ways.refresh_displays(held, self.measured, now=now)
            self.settings = held
        else:
            shared = dict(platform="windows", own_displays=self.measured, now=now, capable=set(held["layout"]))
            out = (crossing_state.displays_changed(held, **shared) if state is None else
                   crossing_state.receive_picture(held, state, source=source, live=None, gone=None, **shared))
            self.settings, changed = out["settings"], out["send_picture"]
        sent = []
        if changed:
            sent = [(peer, self.picture()) for peer in self.inbox]
        if state is not None:
            sent += [(peer, state) for peer in self.inbox if peer != source]
        return sent

    def picture(self):
        return dict(set_at=self.settings["layout_set_at"], by=self.settings["layout_by"],
                    tiles=copy.deepcopy(self.settings["layout"]))


class Desk:
    def __init__(self, layout, measured, order=0, older=()):
        self.now, self.order, self.count = 1000, random.Random(order), 0
        self.computers = {own: Computer(own, layout, measured[own], own in older) for own in layout}

    def post(self, source, sent):
        for peer, state in sent:
            self.computers[peer].inbox[source].append(state)

    def deliver(self):
        ready = [(own, peer) for own, computer in self.computers.items()
                 for peer, waiting in computer.inbox.items() if waiting]
        if not ready:
            return False
        own, source = self.order.choice(ready)
        computer = self.computers[own]
        state = computer.inbox[source].pop(0)
        self.count += 1
        if self.count > 300:
            raise AssertionError("the computers never stop answering each other")
        if settings_sync.layout_arrived(state, computer.settings["layout_set_at"], computer.settings["layout_by"]):
            self.post(own, computer.handle(self.now, state, source))
        return True

    def settle(self):
        while self.deliver():
            pass

    def change(self, own, measured):
        self.computers[own].measured = measured
        self.post(own, self.computers[own].handle(self.now))

    def together(self, steps):
        steps = {own: list(waiting) for own, waiting in steps.items()}
        while any(steps.values()):
            if self.order.random() < .5 and self.deliver():
                continue
            self.now += self.order.random() < .3
            own = self.order.choice([own for own, waiting in steps.items() if waiting])
            self.change(own, steps[own].pop(0))
        self.settle()

    def drag(self, own, peer, **place):
        computer = self.computers[own]
        layout = copy.deepcopy(computer.settings["layout"])
        layout[peer].update(place)
        out = crossing_state.drop(computer.settings, layout, peer, platform="windows", capable=set(layout), live=None,
                                  gone=None, now=self.now, snap_radius=0)
        computer.settings = out["settings"]
        self.post(own, [(other, computer.picture()) for other in computer.inbox])
        self.settle()
        return out["accepted"]


class ScreensChangingTogether(unittest.TestCase):
    pair = {"0": rect(0, 0, 1920, 1080, SPARE), "1": rect(1920, 200, 1728, 1117, "mac:built-in")}
    lone = {"0": rect(0, 0, 1728, 1117, "mac:built-in")}
    tablet = {"0": rect(0, 0, 2560, 1440, "win:third")}
    turned = {"0": rect(0, 0, 1440, 2560, "win:third")}
    small = {"0": rect(0, 0, 1280, 720, LG), "1": rect(1280, 0, 3440, 1440, ROG)}

    def desk(self, order, older=(), three=True):
        measured = {PC: BOTH, MAC: self.pair, THIRD: self.tablet}
        layout = {PC: tile(0, 0, 364, 108, screens(BOTH)), MAC: tile(364, 10, 182, 66, screens(self.pair)),
                  THIRD: tile(20, 108, 128, 72, screens(self.tablet))}
        if not three:
            del layout[THIRD]
        return Desk(layout, measured, order, older)

    def orders(self, older=(), three=True, pause=0, orders=12):
        for order in range(orders):
            away = (ONLY_LG, ONLY_ROG, self.small)[order % 3]
            with self.subTest(order=order):
                held = self.desk(order, older, three)
                before = {own: (one.places(), one.reach()) for own, one in held.computers.items()}
                go = {PC: [away], MAC: [self.lone], THIRD: [self.turned]}
                back = {PC: [BOTH], MAC: [self.pair], THIRD: [self.tablet]}
                if not three:
                    del go[THIRD], back[THIRD]
                if pause:
                    held.together(go)
                    held.now += pause
                    held.together(back)
                else:
                    held.together({own: go[own] + back[own] for own in go})
                self.assertEqual({own: (one.places(), one.reach()) for own, one in held.computers.items()}, before)

    def test_two_computers_waking_together_leave_the_map_alone(self):
        self.orders(three=False)

    def test_three_computers_waking_together_leave_the_map_alone(self):
        self.orders()

    def test_the_map_returns_when_all_change_and_come_back_later(self):
        self.orders(pause=600)

    def test_an_older_computer_among_them_leaves_the_map_alone(self):
        for older in ((PC,), (MAC,), (THIRD,), (PC, THIRD)):
            for pause in (0, 600):
                with self.subTest(older=older, pause=pause):
                    self.orders(older=older, pause=pause, orders=6)

    def test_a_move_made_by_hand_on_another_computer_is_kept(self):
        for wait in (60, 600):
            with self.subTest(wait=wait):
                held = self.desk(1)
                held.together({PC: [self.small], THIRD: [self.turned]})
                held.now += wait
                spot = held.computers[MAC].settings["layout"][PC]
                self.assertTrue(held.drag(MAC, THIRD, x=spot["x"] - 72, y=spot["y"]))
                held.now += wait
                held.together({PC: [BOTH], THIRD: [self.tablet]})
                for computer in held.computers.values():
                    layout = computer.settings["layout"]
                    self.assertFalse(ways.screens_overlap(layout))
                    self.assertEqual(ways._rect_contact(layout[PC], layout[THIRD])[0], "left")

    def test_a_move_made_just_after_the_screens_changed_is_kept_later(self):
        for wait in (2, 30):
            for own in (PC, MAC):
                with self.subTest(wait=wait, own=own):
                    held = self.desk(5)
                    held.together({THIRD: [self.turned]})
                    held.now += wait
                    spot = held.computers[own].settings["layout"][PC]
                    self.assertTrue(held.drag(own, THIRD, x=spot["x"] - 72, y=spot["y"]))
                    moved = held.computers[PC].places()
                    for measured in (self.small, BOTH):
                        held.now += 100
                        held.change(PC, measured)
                        held.settle()
                    for computer in held.computers.values():
                        self.assertEqual(computer.places(), moved)

    def test_a_computer_put_back_by_hand_just_after_the_screens_changed_stays_there(self):
        for own, screens_left in ((PC, ONLY_LG), (MAC, self.small)):
            for wait in (2, 4):
                with self.subTest(own=own, wait=wait):
                    held = self.desk(1, three=False)
                    spots = {peer: (place["x"], place["y"]) for peer, place in held.computers[PC].places().items()}
                    held.change(PC, screens_left)
                    held.settle()
                    held.now += wait
                    moved = MAC if own == PC else PC
                    layout = held.computers[own].settings["layout"]
                    self.assertNotEqual((layout[moved]["x"], layout[moved]["y"]), spots[moved])
                    x, y = (spots[moved][axis] - spots[own][axis] + layout[own]["xy"[axis]] for axis in (0, 1))
                    self.assertTrue(held.drag(own, moved, x=x, y=y))
                    for computer in held.computers.values():
                        tile = computer.settings["layout"][moved]
                        self.assertEqual((tile["x"], tile["y"]), (x, y))

    def test_a_move_made_while_this_computer_slept_is_kept(self):
        for older in ((), (MAC,)):
            for toggle in (False, True):
                with self.subTest(older=older, toggle=toggle):
                    held = self.desk(3, older)
                    held.change(MAC, self.lone)
                    held.settle()
                    held.now += 100
                    asleep = held.computers.pop(PC)
                    for computer in held.computers.values():
                        computer.inbox.pop(PC)
                    held.change(MAC, self.pair)
                    held.settle()
                    held.now += 100
                    spot = held.computers[MAC].settings["layout"][PC]
                    self.assertTrue(held.drag(MAC, THIRD, x=spot["x"] - 128, y=spot["y"]))
                    held.now += 100
                    held.computers[PC] = asleep
                    for own in (MAC, THIRD):
                        held.computers[own].inbox[PC] = []
                    held.post(MAC, [(PC, held.computers[MAC].picture())])
                    held.settle()
                    if toggle:
                        for measured in (self.small, BOTH):
                            held.now += 100
                            held.change(PC, measured)
                            held.settle()
                    for computer in held.computers.values():
                        layout = computer.settings["layout"]
                        self.assertEqual(ways._rect_contact(layout[PC], layout[THIRD])[0], "left")

    def test_a_drag_made_with_a_wrong_idea_of_these_screens_is_taken(self):
        held = self.desk(4, three=False)
        pc, mac = held.computers[PC], held.computers[MAC]
        turned = screens({**BOTH, "1": rect(3840, 720, 3440, 1440, ROG)})
        state = mac.picture()
        state["set_at"] = held.now + 10
        state["tiles"][MAC].update(displays=screens(self.lone), x=-182, y=10)
        state["tiles"][PC].update(displays=turned)
        pc.handle(held.now, state, MAC)
        layout = pc.settings["layout"]
        self.assertEqual(ways._rect_contact(layout[PC], layout[MAC])[0], "left")

    def test_the_memory_keeps_other_screen_sets_when_another_computer_flickers(self):
        held = self.desk(2, three=False)
        start = held.computers[PC].places()
        held.change(PC, ONLY_LG)
        held.settle()
        for width in range(40):
            held.now += 10
            held.change(MAC, {"0": rect(0, 0, 1000 + width, 700, "mac:built-in")})
            held.settle()
        held.change(MAC, self.pair)
        held.settle()
        held.change(PC, BOTH)
        held.settle()
        self.assertEqual(held.computers[PC].places(), start)
        entries = held.computers[PC].settings[crossing_state.SCREEN_MEMORY]["arrangements"]
        self.assertLessEqual(len(entries), crossing_state.MAX_ARRANGEMENTS)


class LinksBetweenOtherComputers(unittest.TestCase):
    def links(self, desk):
        return {(own, peer) for own, one in desk.computers.items() for peer in one.reach()}

    def check(self, tiles, sets, changed, after, older=()):
        layout = {own: tile(*tiles[own], screens(sets[own])) for own in tiles}
        held = Desk(layout, sets, older=older)
        for one in held.computers.values():
            for peer in older:
                one.settings["crossing_desk"]["status"][peer] = profiles.register(
                    dict(app="1.6.4", platform="windows", in_force="desk", profile="desk", row=None, waiting=[]),
                    100, peer)
        before = self.links(held)
        held.change(changed, after)
        held.settle()
        self.assertFalse(ways.screens_overlap(held.computers[changed].settings["layout"]))
        self.assertLessEqual(before, self.links(held))

    def test_turning_the_screen_above_two_linked_computers_keeps_their_link(self):
        self.check({PC: (0, -90, 320, 90), MAC: (0, 0, 160, 100), THIRD: (160, 0, 160, 100)},
                   {PC: {"0": rect(0, 0, 5120, 1440, "a0")}, MAC: {"0": rect(0, 0, 1512, 982, "b0")},
                    THIRD: {"0": rect(0, 0, 1280, 1024, "c0")}},
                   PC, {"0": rect(0, 0, 1440, 5120, "a0")})

    def test_a_smaller_picture_beside_two_linked_computers_keeps_their_link(self):
        self.check({PC: (160, 39, 94, 61), MAC: (0, 0, 160, 100), THIRD: (94, 100, 160, 100)},
                   {PC: {"0": rect(0, 0, 1512, 982, "a0")}, MAC: {"0": rect(0, 0, 1080, 1920, "b0")},
                    THIRD: {"0": rect(0, 0, 3440, 1440, "c0")}},
                   PC, {"0": rect(0, 0, 1024, 768, "a0")})

    def test_computers_moved_together_never_end_up_over_each_other(self):
        bent = {"0": dict(x=0, y=0, w=60, h=50), "1": dict(x=10, y=50, w=60, h=50)}
        own, near = tile(0, 0, 100, 100), tile(100, 0, 100, 100)
        over = {PC: own, MAC: near, THIRD: tile(190, 0, 70, 100, bent)}
        self.assertTrue(ways.screens_overlap(over))
        wanted = {(one, other, "edge") for one, other in ((PC, MAC), (MAC, PC), (MAC, THIRD), (THIRD, MAC))}
        kept = screen_sets.keep_links({**over, MAC: tile(400, 0, 100, 100), THIRD: tile(600, 0, 70, 100, bent)}, over,
                                      over, PC, wanted, {}, lambda _layout: {}, {MAC: {"right"}})
        self.assertFalse(ways.screens_overlap(kept))

    def test_the_way_back_from_the_other_computer_is_kept(self):
        self.check({PC: (0, 0, 108, 192), MAC: (108, -32, 160, 100)},
                   {PC: {"0": rect(0, 0, 1080, 1920, "a0")},
                    MAC: {"0": rect(0, 0, 1280, 1024, "b0"), "1": rect(1280, -855, 3440, 1440, "b1"),
                          "2": rect(0, 1024, 1366, 768, "b2")}},
                   MAC, {"0": rect(0, 0, 3440, 1440, "b1"), "1": rect(3440, 0, 1366, 768, "b2")})

    def test_a_computer_on_the_last_version_can_still_cross_back(self):
        wide = {"0": rect(0, 0, 5120, 1440, "a0")}
        layout = {PC: tile(0, 0, 160, 100, screens(wide)),
                  MAC: tile(-160, -180, 320, 180, {"0": dict(x=0, y=0, w=3840, h=2160)})}
        for app, crosses, kept in (("1.6.4", True, False), ("1.6.5", False, True)):
            with self.subTest(app=app):
                settings = desk(layout)
                settings["crossing_desk"]["status"][MAC] = profiles.register(
                    dict(app=app, platform="mac", in_force="desk", profile="desk", row=None, waiting=[]), 100, MAC)
                out = crossing_state.displays_changed(settings, platform="windows", now=300, capable={PC, MAC},
                                                      own_displays={"0": rect(0, 0, 1440, 5120, "a0")})
                after = out["settings"]["layout"]
                side, start, end = ways._rect_contact(after[MAC], after[PC])
                axis, length = ("y", "h") if side in ("left", "right") else ("x", "w")
                part = after[MAC][length] / 3
                widest = max(min(end, after[MAC][axis] + (third + 1) * part) - max(start, after[MAC][axis] + third * part)
                             for third in range(3))
                self.assertEqual(widest >= after[MAC][length] / 6, crosses)
                self.assertEqual(side == "bottom", kept)


class MatchReportedSizes(unittest.TestCase):
    def match(self, layout):
        settings = desk(layout)
        return settings, crossing_state.match_real_sizes(settings, platform="windows", capable=set(layout),
                                                         live=None, gone=None, now=300)

    def test_a_screen_without_millimetres_is_sized_from_its_resolution(self):
        layout = {PC: tile(0, 0, 113, 47, screens(ONLY_LG)),
                  MAC: tile(113, 0, 90, 47, {"0": dict(x=0, y=0, w=1728, h=1117, mm_w=344, mm_h=223)})}
        _settings, out = self.match(layout)
        self.assertTrue(out["accepted"], out["reason"])
        frame = frames(out["settings"])["0"]
        self.assertAlmostEqual(frame["w"] / frame["h"], 16 / 9, delta=0.03)
        self.assertEqual(out["sizes"]["by_resolution"], [[PC, "0"]])
        self.assertEqual(routes(out["settings"]), {(MAC, "0", "right")})

    def test_the_known_screens_of_a_computer_keep_their_millimetres(self):
        mixed = {"0": rect(0, 0, 3840, 2160, LG), "1": rect(3840, 0, 3440, 1440, ROG, (800, 335))}
        _settings, out = self.match({PC: tile(0, 0, 200, 47, screens(mixed)), MAC: tile(-90, 0, 90, 47, {"0": dict(x=0, y=0, w=1728, h=1117, mm_w=344, mm_h=223)})})
        self.assertTrue(out["accepted"], out["reason"])
        found = frames(out["settings"])
        self.assertAlmostEqual(found["1"]["w"] / found["1"]["h"], 800 / 335, delta=0.03)
        self.assertAlmostEqual(found["0"]["w"] / found["0"]["h"], 16 / 9, delta=0.03)
        self.assertEqual(out["sizes"]["by_resolution"], [[PC, "0"]])

    def test_a_computer_that_reports_nothing_is_named_as_not_sized(self):
        layout = {PC: tile(0, 0, 192, 108, screens(ONLY_LG)), MAC: dict(x=192, y=0, w=90, h=47)}
        settings, out = self.match(layout)
        self.assertEqual(out["sizes"]["not_sized"], [[MAC, ""]])
        self.assertEqual({k: out["settings"]["layout"][MAC][k] for k in "wh"},
                         {k: settings["layout"][MAC][k] for k in "wh"})

    def test_a_screen_whose_resolution_does_not_fit_is_left_alone(self):
        pair = {"0": dict(x=0, y=0, w=5120, h=1440), "1": dict(x=3608, y=-982, w=1512, h=982, mm_w=302, mm_h=196)}
        layout = {PC: tile(0, 0, 240, 135, {"0": dict(x=0, y=0, w=1920, h=1080, mm_w=527, mm_h=296)}),
                  MAC: tile(-640, -189, 640, 303, pair)}
        settings, out = self.match(layout)
        self.assertTrue(out["accepted"], out["reason"])
        self.assertTrue(out["changed"])
        self.assertEqual(routes(out["settings"]), routes(settings))
        self.assertEqual(out["sizes"], {"by_resolution": [], "not_sized": [[MAC, ""]]})
        self.assertEqual({key: out["settings"]["layout"][MAC][key] for key in "wh"}, dict(w=640, h=303))

    def test_matching_moves_a_neighbour_to_stay_beside_it(self):
        layout = {PC: tile(0, 0, 160, 90, {"0": dict(x=0, y=0, w=1920, h=1080, mm_w=300, mm_h=169)}),
                  MAC: tile(160, 0, 320, 90, {"0": dict(x=0, y=0, w=1920, h=1080, mm_w=480, mm_h=270),
                                              "1": dict(x=1920, y=0, w=1920, h=1080, mm_w=600, mm_h=338)})}
        _settings, out = self.match(layout)
        self.assertTrue(out["accepted"], out["reason"])
        self.assertFalse(ways.screens_overlap(out["settings"]["layout"]))
        self.assertEqual(routes(out["settings"]), {(MAC, "0", "right")})


if __name__ == "__main__":
    unittest.main()
