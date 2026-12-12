"""Crossing map acceptance with native events and synthetic, unshown windows."""

import copy
import json
import os
from pathlib import Path
from unittest import mock

import AppKit

from core import crossing_state, desk_zones, identify_screens, protocol, shell_targets
from core.tests.actions_on import setUpModule, tearDownModule  # noqa: F401
from test_crossing_page_machines import Page, BEE, token
import test_paint_tools
from mac_app.tests.design_offscreen import settle
from mac_app.tests.render_gate5 import opaque_capture
import theme
import tokens


class Crossmap(Page):
    event = test_paint_tools.PaintTools.event
    stroke = test_paint_tools.PaintTools.stroke
    tool = test_paint_tools.PaintTools.tool

    def click(self, view, point=None):
        if isinstance(view, AppKit.NSButton):
            view.performClick_(None)
        else:
            test_paint_tools.PaintTools.click(self, view, point)
        settle(self.window.window)

    def choose(self, value):
        choice = self.window.zone_job_choice
        choice.popup.selectItemAtIndex_(next(i for i, row in enumerate(choice.choices) if row[0] == value))
        AppKit.NSApplication.sharedApplication().sendAction_to_from_(
            choice.popup.action(), choice.popup.target(), choice.popup)
        settle(self.window.window)

    def build_map(self, count=2, displays=1):
        peers = [(protocol.id_text(bytes([number]) * 16), token(100 + number),
                  f"Synthetic computer {number}", {"side": "right" if number == 1 else ""})
                 for number in range(1, count)]
        control = self.build(peers)
        settings = copy.deepcopy(self.store.current())
        own = control.own_id()
        settings["layout"].setdefault(own, dict(x=0, y=0, w=160, h=100))["displays"] = {
            str(n): dict(x=n * 160, y=0, w=160, h=100) for n in range(displays)}
        self.store.save_settings(settings)
        control.window.setFrame_display_(((100000, 100000), (900, 900)), False)
        control._show_arrangement()
        settle(control.window)
        return control

    def test_action_legend_fits_after_narrow_wide_narrow_resizing(self):
        control = self.build_map(4)
        control.has_notch = False
        own = control.own_id()
        peers = self.store.current()['peers']
        document = desk_zones.empty()
        jobs = [{'kind': 'cross', 'target': peer['id']} for peer in peers]
        jobs.append({'kind': 'wrap'})
        for index, job in enumerate(jobs):
            document = desk_zones.paint(document, own, '0',
                [{'side': 'left', 'span': [index / 4, (index + 1) / 4]}],
                job, zone_id=f'legend-{index}')
        control._profile_event(crossing_state.set_zone_document, document)
        control._show_arrangement()
        control.crossing_page.show_advanced_edges(True)
        for width in (640, 1300, 640):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(control.window)
            legend = control.edge_key
            with self.subTest(width=width):
                self.assertFalse(legend.isHiddenOrHasHiddenAncestor())
                self.assertEqual(len(legend.arrangedSubviews()), 5)
                self.assertEqual(str(control._edge_table_rows[0][0].stringValue()), "Area")
                self.assertLessEqual(legend.bounds().size.width,
                                     control.pages['crossing'].contentView().bounds().size.width + 1)
                items = list(legend.arrangedSubviews())
                for index, item in enumerate(items):
                    rect = item.convertRect_toView_(item.bounds(), legend)
                    self.assertGreaterEqual(AppKit.NSMinX(rect), -1)
                    self.assertLessEqual(AppKit.NSMaxX(rect), legend.bounds().size.width + 1)
                    for other in items[index + 1:]:
                        other_rect = other.convertRect_toView_(other.bounds(), legend)
                        self.assertFalse(AppKit.NSIntersectsRect(rect, other_rect))
                self.assertFalse(control.window.isVisible())

    def test_one_to_five_computers_and_displays_remain_inside_the_map(self):
        control = self.build_map(5, displays=2)
        all_tiles = copy.deepcopy(control.atlas_canvas.tiles)
        for count in range(1, 6):
            keys = list(all_tiles)[:count]
            control.atlas_canvas.tiles = {key: all_tiles[key] for key in keys}
            for appearance in ("dark", "light"):
                theme.set_dark(appearance == "dark")
                control.window.setAppearance_(theme.appearance_named(appearance == "dark"))
                theme.repaint(control.edge_editor)
                for width in (640, 1300):
                    control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                    control.edge_editor.scrollRectToVisible_(control.edge_editor.bounds())
                    settle(control.window)
                    surface = control.edge_canvas
                    frames = surface.map_frames()
                    settle(control.window)
                    self.assertEqual({row[0] for row in frames}, set(keys))
                    for _computer, _display, _label, (x, y, w, h) in frames:
                        self.assertGreater(w, 120)
                        self.assertGreaterEqual(x, 0)
                        self.assertGreaterEqual(y, 0)
                        self.assertLessEqual(x + w, surface.bounds().size.width + .5)
                        self.assertLessEqual(y + h, surface.bounds().size.height + .5)
                    self.assertFalse(control.pages["crossing"].hasHorizontalScroller())
                    self.assertFalse(control.window.isVisible())
                    directory = os.environ.get("BEAMER_CROSSMAP_RENDER_DIR")
                    if directory and count in (1, 5):
                        path = Path(directory)
                        path.mkdir(parents=True, exist_ok=True)
                        (path / f"map-{count}-{appearance}-{width}.png").write_bytes(opaque_capture(control.edge_editor))
                        (path / f"page-{count}-{appearance}-{width}.png").write_bytes(opaque_capture(control.pages["crossing"].documentView()))

    def test_every_screen_tile_names_its_computer_and_screen(self):
        control = self.build_map(5, displays=2)
        theme.set_dark(True)
        control.window.setAppearance_(theme.appearance_named(True))
        labels = control.atlas_canvas.labels
        scenes = []
        render_dir = os.environ.get("BEAMER_MAPTILE_RENDER_DIR")
        for width in (640, 1300):
            control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
            settle(control.window)
            template = control.edge_canvas
            surface = type(template).alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, width, 216))
            surface.setup(control)
            for attribute in ("tool", "document", "runtime_paths", "runtime_routes", "computer", "display",
                              "selected_zone", "selected_part", "read_only", "locked", "corners",
                              "has_notch", "notch_on"):
                setattr(surface, attribute, getattr(template, attribute))
            frames = surface.map_frames()
            surface.setFrameSize_((width, surface.map_height.constant()))
            surface.setNeedsDisplay_(True)
            self.assertEqual(len(frames), 6)
            self.assertAlmostEqual(surface.bounds().size.width, width)
            # Every row keeps one tile width, so a short last row lines up under the full ones.
            self.assertEqual(len({rect[0] for *_identity, rect in frames}), 3 if width == 640 else 6)
            containers = []
            for computer, display, label, rect in frames:
                x, y, tile_width, height = rect
                machine_box = (x + 8, y + 4, tile_width - 16, 16)
                screen_box = (x + 12, y + height / 2 - 9, tile_width - 24, 18)
                status_box = (x + 12, y + height - 18, tile_width - 24, 14)
                with self.subTest(width=width, computer=computer, display=display):
                    self.assertEqual(label.splitlines(), [labels[computer], f"Screen {int(display) + 1}"])
                    self.assertGreater(tile_width, 120)
                    for bx, by, bw, bh in (machine_box, screen_box, status_box):
                        self.assertGreaterEqual(bx, x)
                        self.assertGreaterEqual(by, y)
                        self.assertLessEqual(bx + bw, x + tile_width)
                        self.assertLessEqual(by + bh, y + height)
                    self.assertLessEqual(machine_box[1] + machine_box[3], screen_box[1])
                    self.assertLessEqual(screen_box[1] + screen_box[3], status_box[1])
                containers.append({"id": f"{computer}-{display}", "rect": list(rect), "minInset": 8,
                                   "texts": [{"id": "machine", "rect": list(machine_box)},
                                             {"id": "screen", "rect": list(screen_box)},
                                             {"id": "status", "rect": list(status_box)}]})
            scenes.append({"id": f"map/dark/{width}", "containers": containers})
            if render_dir:
                path = Path(render_dir)
                path.mkdir(parents=True, exist_ok=True)
                (path / f"mac-map-{width}.png").write_bytes(opaque_capture(surface))
        if render_dir:
            source_sha = os.environ.get("BEAMER_MAPTILE_SOURCE_SHA", "")
            self.assertRegex(source_sha, r"^[a-f\d]{40}$")
            (Path(render_dir) / "mac-geometry.json").write_text(
                json.dumps({"version": 1,
                            "source": {"sha": source_sha, "platform": "macOS-AppKit", "units": "pt"},
                            "expectedScenes": [scene["id"] for scene in scenes],
                            "scenes": scenes}, indent=2) + "\n", encoding="utf-8")

    def test_reported_and_unknown_screens_keep_actual_painted_label_regions(self):
        control = self.build_map(5, displays=2)
        all_tiles = copy.deepcopy(control.atlas_canvas.tiles)
        scenes = []
        for count in range(1, 6):
            control.atlas_canvas.tiles = dict(list(all_tiles.items())[:count])
            for appearance in ("dark", "light"):
                theme.set_dark(appearance == "dark")
                control.window.setAppearance_(theme.appearance_named(appearance == "dark"))
                for width in (640, 1300):
                    control.window.setFrame_display_(((100000, 100000), (width, 900)), False)
                    settle(control.window)
                    surface = control.edge_canvas
                    frames = surface.map_frames()
                    settle(control.window)
                    with mock.patch.object(surface, "_words", wraps=surface._words) as words:
                        opaque_capture(surface)
                    # AppKit may run drawRect_ more than once for one cached capture (twice on
                    # macOS 27); every pass must paint the same three labels per screen tile.
                    drawn = [(call.args, call.kwargs) for call in words.call_args_list]
                    per_pass = len(frames) * 3
                    self.assertTrue(drawn and len(drawn) % per_pass == 0, (len(drawn), per_pass))
                    for start in range(per_pass, len(drawn), per_pass):
                        self.assertEqual(drawn[start:start + per_pass], drawn[:per_pass])
                    containers = []
                    for index, (computer, display, label, (x, y, w, h)) in enumerate(frames):
                        calls = words.call_args_list[index * 3:index * 3 + 3]
                        self.assertEqual([call.args[0] for call in calls[:2]], label.splitlines())
                        self.assertGreater(w, 120)
                        texts = []
                        for name, call in zip(("machine", "screen", "status"), calls):
                            bx, by, bw, bh = call.args[1]
                            self.assertGreater(bw, 20)
                            self.assertGreater(bh, 0)
                            self.assertGreaterEqual(bx, x - 8)
                            self.assertLessEqual(bx + bw, x + w + 8)
                            self.assertGreaterEqual(by, y)
                            self.assertLessEqual(by + bh, y + h + 56)
                            texts.append(dict(id=name, rect=list(call.args[1])))
                        # The screen's caption/status allowance is part of the painted map cell.
                        containers.append(dict(id=f"{computer}-{display}",
                            rect=[x - 16, y, w + 32, h + 56], minInset=8, texts=texts))
                    scenes.append(dict(id=f"map/{count}/{appearance}/{width}", containers=containers))
                    self.assertFalse(control.window.isVisible())
        directory = os.environ.get("BEAMER_CROSSMAP_GEOMETRY_DIR")
        if directory:
            destination = Path(directory)
            destination.mkdir(parents=True, exist_ok=True)
            (destination / "geometry.json").write_text(json.dumps(dict(version=1,
                source=dict(sha=os.environ["BEAMER_CROSSMAP_SOURCE_SHA"], platform="macOS-AppKit", units="pt"),
                expectedScenes=[scene["id"] for scene in scenes], scenes=scenes), indent=2) + "\n")

    def test_clear_tool_removes_the_drawn_path_for_peer_and_selected_peer_from_own_screen(self):
        control = self.build_map(2)
        peer = control.settings_store.current()["peers"][0]["id"]
        drawing = {"display": "0", "path": [{"side": "right", "span": [0.2, 0.8]}]}
        control._write_drawing(peer, drawing)
        self.tool("clear")
        surface = control.edge_canvas
        rect = next(row[3] for row in surface.map_frames() if row[0] == peer)
        x, y, width, height = rect
        self.click(surface, (x + width / 2, y + height / 2))
        entry = next(row for row in control.settings_store.current()["peers"] if row["id"] == peer)
        self.assertNotIn("drawn", entry)

        control._write_drawing(peer, drawing)
        own = control.own_id()
        rect = next(row[3] for row in surface.map_frames() if row[0] == own)
        x, y, width, height = rect
        self.click(surface, (x + width / 2, y + height / 2))
        entry = next(row for row in control.settings_store.current()["peers"] if row["id"] == peer)
        self.assertNotIn("drawn", entry)

    def test_keyboard_clear_and_empty_hint_and_map_lock(self):
        control = self.build_map(2)
        peer = control.settings_store.current()["peers"][0]["id"]
        drawing = {"display": "0", "path": [{"side": "right", "span": [0.2, 0.8]}]}
        control._write_drawing(peer, drawing)
        self.tool("clear")
        control.edge_canvas.computer = control.own_id()
        control.edge_canvas.reset_keyboard_draft()
        self.assertTrue(control.edge_canvas.activate_keyboard_target())
        entry = next(row for row in control.settings_store.current()["peers"] if row["id"] == peer)
        self.assertNotIn("drawn", entry)
        self.assertFalse(control._clear_drawing_from_map(peer))
        self.assertEqual(control.edge_tool_note.text, "This computer has no drawn crossing path.")
        control._refresh_zone_editor()
        self.assertEqual(control.edge_tool_note.text, "This computer has no drawn crossing path.")
        control._write_drawing(peer, drawing)
        control._refresh_zone_editor()
        self.assertEqual(control.edge_tool_note.text,
                         "Clear: click a computer to remove its drawn crossing path.")
        control._toggle_screen_lock(control.edge_canvas.computer, control.edge_canvas.display)
        self.assertFalse(control._clear_drawing_from_map(peer))
        entry = next(row for row in control.settings_store.current()["peers"] if row["id"] == peer)
        self.assertIn("drawn", entry)
        # Locking the selected screen returns the tool to Select, so the plain guidance shows.
        self.assertEqual(control.edge_tool_note.text, "Choose an action, then drag along an edge.")

    def test_clearing_a_drawing_after_an_empty_target_restores_clear_guidance(self):
        control = self.build_map(3)
        empty_peer, drawn_peer = [entry["id"] for entry in control.settings_store.current()["peers"]]
        drawing = {"display": "0", "path": [{"side": "right", "span": [0.2, 0.8]}]}
        control._write_drawing(drawn_peer, drawing)
        self.tool("clear")
        self.assertFalse(control._clear_drawing_from_map(empty_peer))
        self.assertTrue(control._clear_drawing_from_map(drawn_peer))
        self.assertEqual(control.edge_tool_note.text,
                         "Clear: click a computer to remove its drawn crossing path.")

    def test_saved_shell_target_is_rendered_selected_and_restored_without_launching_a_process(self):
        target = dict(platform="mac", app="Terminal", pid=123, started="synthetic-start",
                      window="synthetic-window", session="synthetic-session", title="Synthetic shell")
        windows = self.enterContext(mock.patch("shell_windows_mac.windows", return_value=[target]))
        launch = self.enterContext(mock.patch("subprocess.Popen", side_effect=AssertionError("process launch forbidden")))
        activate = self.enterContext(mock.patch("shell_windows_mac.activate", side_effect=AssertionError("window activation forbidden")))
        control = self.build_map(1)
        editor = control.local_actions_editor
        key = shell_targets.option(target)
        self.assertIn(key, dict(editor.action.choices))
        windows.reset_mock()
        control._refresh_zone_editor()
        windows.assert_not_called()
        self.assertFalse(any(value.startswith("shell:") for value, _title in control.zone_job_choice.choices))
        job = {"kind": "shell", "shell": target}
        document = desk_zones.paint(control._local_zone_document(), control.own_id(),
            control.edge_canvas.display, [{"side": "left", "span": [.2, .7]}], job, zone_id="saved-shell")
        control._profile_event(crossing_state.set_zone_document, document)
        windows.return_value = []
        editor.refresh_shell_choices()
        self.assertNotIn(key, editor.shell_targets)
        self.assertTrue(any(group["job"] == job for group in control.edge_canvas.visual_groups()))
        x, y, w, h = control.edge_canvas.screen_rect()
        self.assertEqual(control._local_zone_document()["zones"][0]["job"], job)
        self.tool("select")
        self.click(control.edge_canvas, (x, y + h * .4))
        self.assertEqual(control.zone_job_choice.value, key)
        self.assertEqual(control._selected_zone_job(), job)
        self.assertEqual(control.zone_job_choice.popup.titleOfSelectedItem(), "Existing terminal window")
        control._select_page("features")
        control._select_page("crossing")
        control._show_arrangement()
        self.assertEqual(control._local_zone_document()["zones"][0]["job"], job)
        self.assertTrue(any(group["job"] == job for group in control.edge_canvas.visual_groups()))
        control.edge_new_button.view.performClick_(None)
        self.assertFalse(any(value.startswith("shell:") for value, _title in control.zone_job_choice.choices))
        launch.assert_not_called()
        activate.assert_not_called()

    def test_clear_resets_inherited_zones_only_on_the_clicked_display(self):
        control = self.build_map(1, displays=2)
        document = desk_zones.paint(desk_zones.empty(), control.own_id(), None,
            [{"side": "left", "span": [0, 1]}], {"kind": "wrap"}, zone_id="all-displays")
        control._profile_event(crossing_state.set_zone_document, document)
        self.tool("reset")
        x, y, w, h = control.edge_canvas.screen_rect()
        self.click(control.edge_canvas, (x + w / 2, y + h / 2))
        document = control._local_zone_document()
        self.assertTrue(desk_zones.validate(document))
        self.assertEqual({row["display"] for row in document["zones"]}, {"1"})
        self.assertEqual(control.edge_canvas.visual_groups(), [])
        self.assertTrue(control.edge_canvas.visual_groups(control.own_id(), "1"))

    def _reversed_displays(self, control):
        # Stored out of spatial order: display "1" is the left-hand screen.
        settings = copy.deepcopy(self.store.current())
        settings["layout"][control.own_id()]["displays"] = {
            "0": dict(x=160, y=0, w=160, h=100), "1": dict(x=0, y=0, w=160, h=100)}
        self.store.save_settings(settings)
        control._show_arrangement()
        settle(control.window)

    def test_map_screen_numbers_match_identify_screens_and_a_click_selects_that_screen(self):
        control = self.build_map(2, displays=2)
        self._reversed_displays(control)
        surface = control.edge_canvas
        own = control.own_id()
        self.assertEqual(identify_screens.display_numbers(control.atlas_canvas.tiles[own]), {"1": 1, "0": 2})
        frames = [row for row in surface.map_frames() if row[0] == own]
        self.assertEqual([(display, label.splitlines()[1]) for _, display, label, _ in frames],
                         [("1", "Screen 1"), ("0", "Screen 2")])
        x, y, w, h = frames[0][3]
        self.click(surface, (x + w / 2, y + h / 2))
        self.assertEqual(surface.display, "1")

    def test_arrange_draws_each_screen_as_its_own_named_numbered_tile(self):
        control = self.build_map(2, displays=2)
        page = control.crossing_page
        atlas = control.atlas_canvas
        own = control.own_id()
        peer = next(key for key in atlas.tiles if key != own)
        self.assertFalse(page.frame.isHiddenOrHasHiddenAncestor())
        # Two screens: no machine box; computer name appears once above the cluster,
        # and each screen shows Screen 1 / Screen 2 with its badge number.
        self.assertTrue(atlas.layer_for_tile[own].isHidden())
        screens = [layer for layer in atlas.display_layers[own] if not layer.isHidden()]
        self.assertEqual(len(screens), 2)
        first, second = sorted(screens, key=lambda layer: layer.frame().origin.x)
        self.assertGreaterEqual(AppKit.NSMinX(second.frame()) - AppKit.NSMaxX(first.frame()), 3.5)
        for layer in screens:
            self.assertGreaterEqual(layer.borderWidth(), 1)
        self.assertTrue(atlas.label_for_tile[own].isHidden())
        header = atlas.cluster_header_layers[own]
        self.assertFalse(header.isHidden())
        self.assertEqual(str(header.string()), atlas.labels[own])
        self.assertLessEqual(AppKit.NSMaxY(header.frame()), AppKit.NSMinY(first.frame()) + 1)
        screen_labels = sorted(str(layer.sublayers()[0].string()) for layer in screens if not layer.sublayers()[0].isHidden())
        self.assertEqual(screen_labels, ["Screen 1", "Screen 2"])
        numbers = sorted(str(badge.string()) for badge in atlas.display_number_layers[own] if not badge.isHidden())
        self.assertEqual(numbers, ["1", "2"])
        # One screen keeps its single machine tile.
        self.assertFalse(atlas.layer_for_tile[peer].isHidden())

    def test_map_card_fills_the_page_column_full_screen(self):
        control = self.build_map(3, displays=2)
        for width, height in ((900, 640), (1728, 1050)):
            control.window.setContentSize_((width, height))
            settle(control.window)
            page = control.crossing_page
            column = page.main.frame().size.width
            own = {"map": control.edge_editor}
            with self.subTest(width=width):
                self.assertLessEqual(column, tokens.CROSSING_CONTENT_MAX + 1)
                self.assertAlmostEqual(page.sections["map"].view.frame().size.width,
                                       control.edge_editor.frame().size.width, delta=1)
                for key, section in page.sections.items():
                    if not section.view.isHiddenOrHasHiddenAncestor():
                        expected = own[key].frame().size.width if key in own else column
                        self.assertAlmostEqual(section.view.frame().size.width, expected, delta=1, msg=key)

    def test_vm_setup_opens_inside_the_mapping_area(self):
        control = self.build_map()
        control.crossing_page.show_advanced_edges(True)
        disclosure = control.crossing_page.grouped_vm
        self.assertTrue(disclosure.view.isDescendantOf_(control.crossing_page.advanced_edges))
        self.click(disclosure.button.view)
        self.assertTrue(disclosure.is_open)
        self.assertFalse(disclosure.well.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(control.display_peer_editor.host.view.isHiddenOrHasHiddenAncestor())
        self.assertFalse(control.window.isVisible())

    def test_arrange_uses_the_same_area_and_returns_to_the_tools(self):
        control = self.build_map()
        page = control.crossing_page
        self.assertTrue(page.frame.isDescendantOf_(control.edge_editor))
        self.assertTrue(page.mapping_stage.isDescendantOf_(page.advanced_edges))
        self.assertFalse(page.frame.isHiddenOrHasHiddenAncestor())
        page.show_advanced_edges(True)
        self.assertEqual(control.crossing_toolbar.superview(), page.map_body)
        self.assertFalse(control.edge_canvas.isHiddenOrHasHiddenAncestor())
        self.assertFalse(control.crossing_tool.view.isHidden())
        page.show_advanced_edges(False)
        self.assertFalse(page.frame.isHiddenOrHasHiddenAncestor())
        self.assertTrue(control.edge_canvas.isHiddenOrHasHiddenAncestor())

    def test_draw_tool_exits_arrangement_and_leaves_the_edge_editor_ready(self):
        control = self.build_map()
        page = control.crossing_page
        page.show_advanced_edges(True)

        self.tool("draw")

        self.assertTrue(page.showing_advanced_edges)
        self.assertFalse(control.edge_canvas.isHiddenOrHasHiddenAncestor())
        self.assertEqual(control.edge_canvas.tool, "draw")

    def test_reset_selected_before_arranging_resets_map_screens(self):
        control = self.build_map(displays=2)
        control.atlas_canvas.set_easy_mode(False)
        self.tool("reset")
        self.assertTrue(control.atlas_canvas.reset_mode)
        self.tool("select")
        self.assertFalse(control.atlas_canvas.reset_mode)

    def test_first_remote_stroke_keeps_native_column_geometry_after_resize(self):
        from test_profiles_page import ProfilePage
        control = ProfilePage.desk(self, enabled=True)
        for width, height in ((640, 900), (816, 900), (1300, 900), (1000, 500)):
            with self.subTest(width=width, height=height):
                control._atlas_selected(control.own_id())
                control.window.setFrame_display_(((100000, 100000), (width, height)), False)
                settle(control.window)
                scroll = control.pages["crossing"]
                clip_width = scroll.contentView().bounds().size.width
                body = control.page_bodies["crossing"]
                inset = (tokens.GROUPED["column_inset"] if "crossing" in control.grouped_pages
                         else tokens.PAGE_INSET if clip_width >= 640 else tokens.CARD_PADDING)
                column_width = min(tokens.CROSSING_CONTENT_MAX, clip_width - 2 * inset)
                self.assertEqual(control.crossing_stage_width.constant(), column_width)
                self.assertEqual(body.frame().size.width, column_width)
                column_rect = body.convertRect_toView_(body.bounds(), scroll.documentView())
                # AppKit puts the centred column on a whole point, so an odd spare width rounds by half.
                self.assertAlmostEqual(AppKit.NSMinX(column_rect), (clip_width - column_width) / 2, delta=0.5)
                self.assertGreaterEqual(AppKit.NSMinX(column_rect), inset)
                self.assertLessEqual(AppKit.NSMaxX(column_rect), clip_width - inset)
                surface = control.edge_canvas
                frame = next(row[3] for row in surface.map_frames() if row[0] == BEE)
                views = (scroll, scroll.contentView(), body, control.crossing_stage_host, surface)
                # Selecting another computer changes the deck's rows and height, not its column.
                before = [(view.frame().origin.x, view.frame().size.width) for view in views]
                x, y, w, h = frame
                self.click(surface, (x + w / 2, y + h / 2))
                settle(control.window)
                self.assertEqual(surface.computer, BEE)
                self.assertEqual(surface.screen_rect(), frame)
                self.assertEqual([(view.frame().origin.x, view.frame().size.width)
                                  for view in views], before)
                self.assertFalse(control.window.isVisible())
