"""Source and model checks only: never import an AppKit owner or create NSApplication."""

import ast
import base64
import copy
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "mac_app"))

import machines
import pages
import tokens
from core import group_runtime, peerlist


def method(file, name, **namespace):
    tree = ast.parse((ROOT / "mac_app" / file).read_text())
    node = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)
    node.decorator_list = []
    module = ast.Module(body=[node], type_ignores=[])
    env = {"tr": lambda text: text, **namespace}
    exec(compile(ast.fix_missing_locations(module), file, "exec"), env)
    return env[name]


def source(file, name):
    tree = ast.parse((ROOT / "mac_app" / file).read_text())
    node = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name)
    return ast.unparse(node)


class Column:
    def __init__(self, vertical=True, spacing=0):
        self.vertical = vertical
        self.spacing = spacing
        self.children = []

    def addArrangedSubview_(self, view):
        self.children.append((view, False))


def add(parent, view, full_width=True):
    parent.children.append((view, full_width))


class FlatPagesTests(unittest.TestCase):
    def test_sidebar_siblings_and_first_run_destinations(self):
        self.assertEqual(pages.KEYS[-4:], ("audio", "computers", "readiness", "app"))
        self.assertEqual(pages.opening_page(None, False, True, False), "readiness")
        self.assertEqual(pages.opening_page(None, True, True, False), "computers")
        self.assertEqual(pages.opening_page("computers", True, True, True), "computers")
        self.assertEqual(pages.footer("computers"), pages.FOOTER_RUNNING)

    def test_pairing_is_above_the_list_with_one_entry_and_no_page_ledger(self):
        # The module is built in steps so idle page warming can spread the work.
        panel = source("machines_panel.py", "_machines_module_steps")
        self.assertLess(panel.index("module.add(self.pair_actions)"), panel.index("module.add(self.pairing_host)"))
        self.assertLess(panel.index("module.add(self.pairing_host)"), panel.index("module.add(self.list)"))
        self.assertNotIn("self.nearby_button.view", panel)
        self.assertIn("Pair a computer", panel)
        for name in ("_computers_page", "_readiness_page"):
            text = source("kvm_bridge_app.py", name)
            self.assertNotIn("_mount_capability_page", text)
            self.assertNotIn("_setup_card", text)
        self.assertNotIn("groups_button", source("machines_panel.py", "groups_module"))

    def test_readiness_mounts_all_four_inspectable_sections(self):
        # Readiness builds its two sections through the Grouped page; the shared-desk sections moved
        # to Computers, so the four stay mounted across the two pages.
        def keys(file, name):
            return re.findall(r"section\('([\w-]+)'", source(file, name))
        readiness = source("kvm_bridge_app.py", "_readiness_page")
        self.assertIn("readiness_page.build(self, body)", readiness)
        self.assertNotIn("_mount_capability_page", readiness)
        self.assertEqual(keys("readiness_page.py", "build"), ["access", "link"])
        self.assertEqual(keys("readiness_page.py", "computer_sections"), ["groups", "settings-sharing"])
        self.assertIn("readiness_page.computer_sections(owner, body)", source("grouped_remaining_pages.py", "apply"))

    def controls(self, *, in_use=True, drives=True, key="linked", here=False, name="Studio"):
        send = Mock()
        widgets = SimpleNamespace(stack=Column, add=add, action_button=Mock(return_value=send))
        entry = dict(id="peer-one", token="synthetic-token")
        owner = Mock()
        owner.controller.screen_view_feature = None
        owner._shown = lambda text: text
        owner.controller.book.peers.return_value = [entry]
        owner.controller.owner.on = "peer-one" if here else "local"
        owner.controller.input_ready = True
        row = SimpleNamespace(phone=False, token=entry["token"], label=name, in_use=in_use,
                              drives=drives, state=SimpleNamespace(key=key))
        controls = [SimpleNamespace(view=object()) for _ in range(3)]
        left_out, remove = object(), object()
        column = method("machines_panel.py", "_controls", widgets=widgets)(
            owner, row, controls[0], left_out, None, controls[1], controls[2], remove)
        return column, controls, left_out, remove, send, widgets, owner

    def test_every_desktop_control_is_mounted_without_a_disclosure(self):
        column, controls, left_out, remove, send, widgets, owner = self.controls()
        self.assertTrue(column.vertical)
        self.assertEqual([view for view, _ in column.children[:4]],
                         [controls[0].view, send.view, controls[1].view, controls[2].view])
        self.assertEqual([view for view, _ in column.children[4][0].children], [left_out, remove])
        self.assertTrue(all(fill for _, fill in column.children[:4]))
        widgets.action_button.assert_called_once()
        self.assertEqual(widgets.action_button.call_args.args[0], "Send input to Studio")
        widgets.action_button.call_args.args[1]()
        owner.owner._send_input_to.assert_called_once_with("peer-one")

    def test_offline_and_disabled_states_keep_all_controls_and_disable_send(self):
        for choices in ({"in_use": False}, {"drives": False}, {"key": "unreachable"}, {"key": "dormant"}):
            with self.subTest(choices=choices):
                column, _, _, _, send, _, _ = self.controls(**choices)
                self.assertEqual(len(column.children), 5)
                self.assertEqual(len(column.children[4][0].children), 2)
                send.set_enabled.assert_called_once_with(False)
        _, _, _, _, send, widgets, _ = self.controls(here=True)
        self.assertEqual(widgets.action_button.call_args.args[0], "Bring input back")
        send.set_enabled.assert_called_once_with(True)

    def test_send_allows_handover_while_the_peer_drives_this_mac(self):
        _, _, _, _, send, widgets, owner = self.controls(key="driving")
        send.set_enabled.assert_called_once_with(True)
        widgets.action_button.call_args.args[1]()
        owner.owner._send_input_to.assert_called_once_with("peer-one")

    def test_pure_640_point_geometry_for_one_and_five_computers(self):
        # This is the source's single-column contract, not an AppKit text measurement.
        free = 640 - 56 - 1 - 16
        column_width = method("kvm_bridge_app.py", "page_column_width", tokens=tokens)(free, True)
        self.assertEqual(column_width, free - 2 * tokens.GROUPED["column_inset"])
        row_source = source("machines_panel.py", "_computer_row_view")
        self.assertIn("widgets.pin(body, frame, (0, 20, 0, 20))", row_source)
        # A pin inside a card never goes below the card padding, so the row body sits that far in.
        self.assertIn("max(value, tokens.CARD_PADDING)", source("widgets.py", "pin"))
        card_body_width = column_width - 2 * tokens.GROUPED["option_inset"] - 2 * max(20, tokens.CARD_PADDING)
        switch_source = (ROOT / "mac_app/widgets.py").read_text()
        switch = switch_source[switch_source.index("class Switch:"):switch_source.index("class _ControlBox")]
        self.assertIn('wrap=True', switch)
        for count in (1, 5):
            for _ in range(count):
                column, *_ = self.controls(name="A long synthetic computer name that wraps at the minimum width")
                self.assertTrue(column.vertical)
                self.assertGreater(card_body_width - 34 - 12, 0)
                self.assertEqual(len(column.children), 5)
                self.assertEqual(len(column.children[4][0].children), 2)
                self.assertTrue(all(full_width for _, full_width in column.children[:4]))
                # The two chips hug their titles; the shared widgets cap wrapping buttons at 240 pt.
                self.assertGreaterEqual(card_body_width, 240)

    def test_real_peer_row_model_covers_empty_one_several_and_pairing(self):
        for count, pairing in ((0, False), (1, False), (5, False), (1, True), (5, True)):
            peers = [dict(id=base64.urlsafe_b64encode(bytes([n + 10]) * 16).decode().rstrip("="),
                          token=base64.urlsafe_b64encode(bytes([n + 100]) * 32).decode().rstrip("="),
                          name=f"Computer {n}", platform="windows",
                          host="192.0.2.20", port=24820, in_use=True, send=True, allow_drive=True)
                     for n in range(count)]
            links = {entry["token"]: SimpleNamespace(live=lambda: True, kind="connected", status="") for entry in peers}
            owner = SimpleNamespace(controller=SimpleNamespace(
                cfg=SimpleNamespace(hide_addresses=False),
                book=Mock(read=Mock(return_value=peers), group_runtime=None), links=links, owner=SimpleNamespace(on="local"), driver=None),
                owner=Mock(inbound_ids=Mock(return_value=set())), open=pairing)
            rows = method("machines_panel.py", "rows", machines=machines, peerlist=peerlist,
                          group_runtime=group_runtime)(owner)
            self.assertEqual(len(rows), count)
            self.assertTrue(all(not row.phone and row.in_use and row.drives and row.driven for row in rows))
            self.assertTrue(all(row.state.key == "linked" for row in rows))
            self.assertEqual(owner.open, pairing)
        refresh = source("machines_panel.py", "refresh")
        self.assertIn("wanted = self.open", refresh)
        self.assertIn("self.empty.view.setHidden_(bool(computers))", refresh)

    def test_value_survives_real_page_selection_model_and_return(self):
        saved = {"peers": [{"token": "synthetic", "host_pinned": False}]}
        panel = Mock()
        panel.owner.direction_handler = lambda token, **change: saved["peers"][0].update(change)
        method("machines_panel.py", "_direction")(panel, "synthetic", host_pinned=True)
        expected = copy.deepcopy(saved)
        owner = Mock(page="computers", grouped_disclosures={}, readiness_disclosures=[],
                     pages={key: Mock() for key in ("computers", "readiness")},
                     capability_ledgers={}, page_sections={},
                     settings_store=Mock(current=Mock(return_value=saved)),
                     _page_text={key: (key, key) for key in ("computers", "readiness")},
                     _visited_pages={"computers", "readiness"}, page_disclosures={})
        owner._shown = lambda value: value
        # The page host is an NSStackView: only the page on show is arranged.
        owner.page_host.arrangedSubviews.return_value = [owner.pages["computers"]]
        owner.crossing_ledger.rows = {}
        owner.window.firstResponder.return_value = None
        select = method("kvm_bridge_app.py", "_select_page", pages=pages,
                        AppKit=SimpleNamespace(NSView=type('NativeView', (), {}),
                            NSLayoutConstraint=SimpleNamespace(deactivateConstraints_=Mock(),
                                                               activateConstraints_=Mock())))
        select(owner, "readiness")
        select(owner, "computers")
        self.assertEqual(saved, expected)
        self.assertTrue(saved["peers"][0]["host_pinned"])
        owner.settings_store.save.assert_not_called()
        owner.settings_store.save_settings.assert_not_called()

    def test_send_uses_the_selected_peer_and_returns_input(self):
        send = method("kvm_bridge_app.py", "_send_input_to")
        owner = Mock()
        owner.controller.input_ready = True
        owner.controller.redirecting = False
        send(owner, "second-peer")
        owner.controller.set_redirecting.assert_called_once_with(True, peer="second-peer", reason="menu")
        owner.controller.set_redirecting.reset_mock()
        owner.controller.redirecting = True
        owner.controller.owner.on = "second-peer"
        send(owner, "second-peer")
        owner.controller.set_redirecting.assert_called_once_with(False, peer="second-peer", reason="menu")

    def test_return_input_does_not_require_capture_permissions(self):
        send = method("kvm_bridge_app.py", "_send_input_to")
        owner = Mock()
        owner.controller.input_ready = False
        owner.controller.redirecting = True
        owner.controller.owner.on = "second-peer"
        send(owner, "second-peer")
        owner.controller.set_redirecting.assert_called_once_with(False, peer="second-peer", reason="menu")
        owner._say.assert_not_called()

    def test_send_still_requires_capture_permissions(self):
        send = method("kvm_bridge_app.py", "_send_input_to")
        explain = method("kvm_bridge_app.py", "_explain_capture")
        for grants, step in (((False, True), "Allow Beamer in Accessibility."),
                             ((True, False), "Allow Beamer in Input Monitoring."),
                             ((True, True), "Relaunch Beamer to start capturing input.")):
            owner = Mock()
            owner._setup_grants.return_value = grants
            owner._explain_capture = lambda: explain(owner)
            owner.controller.input_ready = False
            owner.controller.redirecting = False
            send(owner, "second-peer")
            owner.controller.set_redirecting.assert_not_called()
            owner._sidebar_select.assert_called_once_with("readiness")
            prefix = "This Mac cannot send input yet. " if all(grants) else "This Mac cannot send input. "
            owner._say.assert_called_once_with(prefix + step, "fault")


if __name__ == "__main__":
    unittest.main()
