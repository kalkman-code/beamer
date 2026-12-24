import copy
import unittest

from core import physical_displays, receiver, settings_sync, protocol, ways
from core.tests import made_up_time
from core.tests.responder_harness import HERE, B


def screen(w=1920, h=1080, mm_w=480, mm_h=270, x=0, y=0):
    return dict(x=x, y=y, w=w, h=h, mm_w=mm_w, mm_h=mm_h)


@made_up_time.each_test
class PhysicalDisplayTests(unittest.TestCase):
    def test_equal_physical_monitors_have_equal_map_frames_despite_different_resolutions(self):
        native = {"0": screen(), "1": screen(w=3840, h=2160, y=1080)}
        own, peer = protocol.id_text(HERE), protocol.id_text(B)
        layout = {own: dict(x=0, y=0, w=160, h=180, displays={"0": screen(h=2160, mm_h=540)}),
                  peer: dict(x=160, y=0, w=160, h=180, displays=native)}
        matched, unknown = physical_displays.match_real_sizes(layout, anchor=own)
        frames = ways._display_frames(matched[peer])
        self.assertEqual(unknown, [])
        self.assertEqual(matched[peer]["displays"], native)
        self.assertEqual(frames[0]["w"], frames[1]["w"])
        self.assertEqual(frames[0]["h"], frames[1]["h"])
        contacts = ways.display_contacts(matched[own], matched[peer])
        source = ways._display_frames(matched[own])[0]
        spans = [(round((contact[1]-source["y"])/source["h"], 6),
                  round((contact[2]-source["y"])/source["h"], 6))
                 for _, contact, _ in contacts if contact[0] == "right"]
        self.assertEqual(spans, [(0.0, 0.5), (0.5, 1.0)])
        settings = dict(machine_id=own, layout=matched, zones=[], peers=[dict(id=peer, port=24820, side="right",
                        send=True, in_use=True, ways=dict(edge=True, thirds=list(ways.PARTS), edges=[], corner=False, notch=False))])
        zones = ways.compile_layout(settings, matched, platform="mac", capable={own, peer}, now=100)["settings"]["zones"]
        self.assertEqual([zone["contact_span"] for zone in zones], [[0.0, 0.5], [0.5, 1.0]])
        self.assertEqual([zone["target_span"] for zone in zones], [[0.0, 1.0], [0.0, 1.0]])

    def test_matching_is_idempotent_and_profiles_restore_display_pictures(self):
        from core import crossing_state, profiles
        from core.tests.test_profiles import raw
        original = raw()
        own, peer = original["machine_id"], original["peers"][0]["id"]
        native = {"0": screen(mm_w=481), "1": screen(w=3840, h=2160, x=1920, mm_w=481)}
        original["layout"][own].update(displays=native, display_offsets={"1": dict(x=1200, y=1200)})
        matched, _ = physical_displays.match_real_sizes(original["layout"], own)
        self.assertEqual(physical_displays.match_real_sizes(matched, own)[0], matched)
        original["layout"] = matched
        saved, _ = profiles.before_load(original, now=100)
        saved, _ = profiles.after_load(saved, platform="mac", now=100)
        saved = crossing_state.set_same_ways(saved, True, platform="mac", now=101)["settings"]
        made = crossing_state.new_profile(saved, "Other desk", platform="mac", now=102)
        other = next(key for key in made["settings"]["crossing_desk"]["profiles"] if key != profiles.DESK_ID)
        away = crossing_state.switch_profile(made["settings"], other, platform="mac", capable={own, peer}, now=103)
        self.assertTrue(away["accepted"])
        returned = crossing_state.switch_profile(away["settings"], profiles.DESK_ID, platform="mac", capable={own, peer}, now=104)
        self.assertTrue(returned["accepted"])
        self.assertEqual(returned["settings"]["layout"][own]["display_picture"], matched[own]["display_picture"])
        self.assertEqual(returned["settings"]["layout"][own]["displays"], native)

    def test_physical_picture_survives_wire_refresh_and_profile_storage(self):
        from core import profiles
        own = protocol.id_text(HERE)
        native = {"0": screen(), "1": screen(w=3840, h=2160, x=1920)}
        layout, _ = physical_displays.match_real_sizes({own: dict(x=0, y=0, w=160, h=100, displays=native)})
        envelope = dict(on=False, set_at=0, by=own, layout=dict(set_at=100, by=own, tiles=layout))
        picture = layout[own]["display_picture"]
        parsed = settings_sync.read_layout_state(envelope, now=100)
        self.assertEqual(parsed["tiles"][own]["display_picture"], picture)
        stored = profiles._picture(dict(set_at=100, by=own, tiles=layout))
        self.assertEqual(stored["tiles"][own]["display_picture"], picture)
        envelope["desk"] = dict(profiles={profiles.DESK_ID: dict(picture=stored)})
        legacy = settings_sync.for_capabilities(envelope, {"layout", "displays"})
        self.assertNotIn("display_picture", legacy["layout"]["tiles"][own])
        legacy_profiles = settings_sync.for_capabilities(envelope, {"layout", "displays", "profiles"})
        self.assertNotIn("display_picture", legacy_profiles["desk"]["profiles"][profiles.DESK_ID]["picture"]["tiles"][own])
        self.assertEqual(envelope["desk"]["profiles"][profiles.DESK_ID]["picture"]["tiles"][own]["display_picture"], picture)
        held = dict(machine_id=own, layout=copy.deepcopy(layout))
        own_displays = physical_displays.measured_map(
            {key: receiver.crossing.Rect(rect["x"], rect["y"], rect["w"], rect["h"]) for key, rect in native.items()},
            {key: (rect["mm_w"], rect["mm_h"]) for key, rect in native.items()})
        ways.refresh_displays(held, own_displays, now=101)
        self.assertEqual(held["layout"][own]["display_picture"], picture)
        self.assertEqual(ways.derive_layout(held)[own]["display_picture"], picture)

    def test_malformed_physical_picture_cannot_enter_layout_or_profile(self):
        from core import profiles
        own = protocol.id_text(HERE)
        good = {"0": dict(x=0, y=0, w=480, h=270)}
        invalid = [{"0": {**good["0"], "x": True}}, {"0": {**good["0"], "w": 0}},
                   {"0": {**good["0"], "h": 5001}}, {"0": {**good["0"], "x": 160001}},
                   {"0": {**good["0"], "other": 1}}]
        for picture in invalid:
            with self.subTest(picture=picture):
                tile = dict(x=0, y=0, w=160, h=90, displays={"0": screen()}, display_picture=picture)
                self.assertFalse(ways._valid_tile_displays(tile))
                self.assertIsNone(profiles._picture(dict(set_at=100, by=own, tiles={own: tile})))
                self.assertIsNone(settings_sync.read_layout_state(dict(on=False, set_at=0, by=own,
                    layout=dict(set_at=100, by=own, tiles={own: tile})), now=100))

    def test_os_measurements_survive_geometry_refresh_and_wire_validation(self):
        own = protocol.id_text(HERE)
        held = dict(machine_id=own, layout={own: dict(x=0, y=0, w=160, h=100)})
        measured = physical_displays.measured_map({"0": receiver.crossing.Rect(0, 0, 1920, 1080)}, {"0": (480, 270)})
        self.assertTrue(ways.refresh_displays(held, measured, now=100))
        self.assertEqual(held["layout"][own]["displays"]["0"], screen())
        envelope = dict(on=False, set_at=0, by=own, layout=dict(set_at=100, by=own, tiles=held["layout"]))
        read = settings_sync.read_layout_state(envelope, now=100)
        self.assertEqual(read["tiles"][own]["displays"]["0"], screen())
        old = settings_sync.for_capabilities(envelope, {"layout", "displays"})
        self.assertNotIn("mm_w", old["layout"]["tiles"][own]["displays"]["0"])
        self.assertIn("mm_w", envelope["layout"]["tiles"][own]["displays"]["0"])

    def test_unknown_or_implausible_physical_measurement_is_not_a_density(self):
        for pair in ((0, 0), (-1, 270), (True, 270), (480, float("nan")), (50000, 270)):
            with self.subTest(pair=pair):
                self.assertIsNone(physical_displays.millimetres(*pair))
        self.assertEqual(physical_displays.millimetres(480.2, 270.4), (480, 270))

    def test_match_sizes_is_explicit_and_uses_the_resolution_when_millimetres_are_missing(self):
        layout = {"a": dict(x=0, y=0, w=160, h=100, displays={"0": screen()}),
                  "b": dict(x=160, y=0, w=160, h=100, displays={"0": screen(mm_w=960, mm_h=540)}),
                  "c": dict(x=320, y=0, w=160, h=100, displays={"0": dict(x=0, y=0, w=1920, h=1080)})}
        original = copy.deepcopy(layout)
        matched, unknown = physical_displays.match_real_sizes(layout)
        self.assertEqual(layout, original)
        self.assertEqual(unknown, [])
        self.assertEqual(physical_displays.size_report(layout), {"by_resolution": [["c", "0"]], "not_sized": []})
        self.assertEqual((matched["b"]["w"], matched["b"]["h"]), (2 * matched["a"]["w"], 2 * matched["a"]["h"]))
        self.assertEqual((matched["c"]["w"], matched["c"]["h"]), (matched["a"]["w"], matched["a"]["h"]))
        manual = ways.resize_tile(matched["a"], 200)
        self.assertEqual(max(manual["w"], manual["h"]), 200)

    def test_physical_pointer_matching_uses_both_axes_and_keeps_manual_multiplier(self):
        scale = receiver.InputScale(pointer=1.5)
        scale.match_displays(screen(), screen(w=3840, h=2160))
        self.assertEqual(scale.move(10, 6), (30, 18))
        scale.match_displays(screen(), None)
        self.assertEqual(scale.move(10, 6), (15, 9))

    def test_focus_carries_bounded_source_display(self):
        msg = protocol.focus_v6(1, HERE, reach=[], source_display="2")
        self.assertEqual(protocol.read_focus(msg, HERE)["source_display"], "2")
        msg["data"]["source_display"] = "x" * 65
        self.assertTrue(protocol.read_focus(msg, HERE)["malformed"])

    def test_match_action_stamps_and_compiles_shared_sizes_without_altering_measurements(self):
        from core import crossing_state
        own, peer = protocol.id_text(HERE), protocol.id_text(B)
        raw = dict(machine_id=own, peers=[dict(id=peer, port=24820, side="right", send=True, in_use=True)],
                   zones=[], layout_set_at=1, layout_by=own,
                   layout={own: dict(x=0, y=0, w=160, h=100, displays={"0": screen()}),
                           peer: dict(x=160, y=0, w=160, h=100, displays={"0": screen(mm_w=960, mm_h=540)})})
        out = crossing_state.match_real_sizes(raw, platform="mac", capable={own, peer},
                                             live=lambda _: True, gone=lambda _: False, now=100)
        self.assertTrue(out["accepted"])
        self.assertTrue(out["send_picture"])
        self.assertEqual(out["settings"]["layout_set_at"], 100)
        self.assertEqual(out["settings"]["layout"][peer]["w"], 320)
        self.assertEqual((out["settings"]["layout"][peer]["x"], out["settings"]["layout"][peer]["y"]),
                         (160, 0))
        self.assertEqual(out["settings"]["layout"][own]["displays"], raw["layout"][own]["displays"])

    def test_match_sizes_never_unlinks_a_three_screen_desk(self):
        from core import crossing_state, profiles

        own, peer = protocol.id_text(HERE), protocol.id_text(B)
        raw = dict(machine_id=own, layout_set_at=1, layout_by=own, zones=[],
                   peers=[dict(id=peer, port=24820, side="right", send=True, in_use=True)],
                   layout={
                       own: dict(x=0, y=0, w=160, h=90, displays={"0": screen(mm_w=300, mm_h=169)}),
                       peer: dict(x=160, y=0, w=320, h=90, displays={
                           "0": screen(), "1": screen(x=1920, mm_w=600, mm_h=338)}),
                   })
        original = copy.deepcopy(raw)
        contacts = ways.display_contacts(raw["layout"][own], raw["layout"][peer])
        self.assertEqual([(contact[0], target["display"]) for _, contact, target in contacts],
                         [("right", "0")])
        out = crossing_state.match_real_sizes(raw, platform="mac", capable={own, peer},
                                             live=lambda _: True, gone=lambda _: False, now=100)
        self.assertTrue(out["accepted"], out["reason"])
        layout = out["settings"]["layout"]
        self.assertFalse(ways.screens_overlap(layout))
        self.assertEqual([(contact[0], target["display"])
                          for _, contact, target in ways.display_contacts(layout[own], layout[peer])],
                         [("right", "0")])
        self.assertEqual(raw, original)
        self.assertEqual(profiles.advanced_edges_on(out["settings"]), profiles.advanced_edges_on(raw))

    def test_match_preserves_restored_two_screen_arrangement(self):
        from core import crossing_state, profiles
        pc, mac = protocol.id_text(HERE), protocol.id_text(B)
        layout = {
            pc: dict(x=160, y=0, w=160, h=100, displays={
                "0": dict(x=-3840, y=0, w=3840, h=2160),
                "1": dict(x=0, y=0, w=3440, h=1440),
            }, display_offsets={"0": dict(x=-70, y=52)}),
            mac: dict(x=0, y=0, w=160, h=100, displays={
                "0": screen(w=1728, h=1117, mm_w=344, mm_h=223),
            }),
        }
        settings = dict(machine_id=pc, peers=[dict(id=mac, side="left", send=True, in_use=True)],
                        layout=layout, zones=[])
        self.assertTrue(ways.screens_overlap(layout))
        matched, _ = physical_displays.match_real_sizes(layout, pc)
        self.assertEqual((matched[mac]["x"], matched[mac]["y"]), (0, 0))
        outcome = crossing_state.match_real_sizes(settings, platform="pc", live=None, gone=None, now=100)
        self.assertEqual(outcome["settings"]["layout"], layout)
        self.assertEqual(profiles.advanced_edges_on(outcome["settings"]), profiles.advanced_edges_on(settings))

    def test_receiver_matches_current_target_display_and_resets_without_context(self):
        from types import SimpleNamespace
        from core.tests.responder_harness import Machine, entry
        machine = Machine([entry(B, "Peer")])
        machine.responder.input_scale = receiver.InputScale()
        low = screen()
        high = screen(w=3840, h=2160, x=1920)
        link = SimpleNamespace(physical_context=(low, {"0": low, "1": high}))
        machine.desktop.set_cursor_position(2000, 100)
        machine.responder._match_pointer_displays(link)
        self.assertEqual(machine.responder.input_scale.move(10, 10), (20, 20))
        machine.desktop.set_cursor_position(100, 100)
        machine.responder._match_pointer_displays(link)
        self.assertEqual(machine.responder.input_scale.move(10, 10), (10, 10))
        link.physical_context = None
        machine.responder._match_pointer_displays(link)
        self.assertEqual(machine.responder.input_scale.move(10, 10), (10, 10))

    def test_encrypted_negotiated_focus_scales_real_receiver_dispatch(self):
        from core.tests.responder_harness import Machine, Initiator, entry, CAPS
        caps = [*CAPS, physical_displays.CAPABILITY]
        machine = Machine([entry(B, "Peer")], caps=caps)
        machine.responder.input_scale = receiver.InputScale(pointer=1.5)
        own, peer = protocol.id_text(HERE), protocol.id_text(B)
        machine.settings.data["layout"] = {
            own: dict(displays={"0": screen(w=3840, h=2160)}),
            peer: dict(displays={"0": screen(), "1": screen(w=3840, h=2160, mm_w=480, mm_h=270)})}
        machine.start()
        self.addCleanup(machine.stop)
        driver = Initiator(machine)
        self.addCleanup(driver.close)
        driver.handshake(driver.hello(caps=caps))
        route = driver.take(source_display="0")
        self.assertEqual(driver.answer(route)[0], protocol.MSG_ACCEPT)
        seq = driver.move(10, 6)
        self.assertIsNotNone(driver.acked(seq))
        self.assertIn(("move", 30, 18), machine.injected())
        route = driver.take(source_display="1", stay=True)
        self.assertEqual(driver.answer(route)[0], protocol.MSG_ACCEPT)
        seq = driver.move(10, 6)
        self.assertIsNotNone(driver.acked(seq))
        self.assertEqual(machine.injected()[-1], ("move", 15, 9))


if __name__ == "__main__":
    unittest.main()
