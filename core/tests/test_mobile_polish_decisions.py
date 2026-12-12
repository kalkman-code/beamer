"""Pure-Python AST checks for Mobile page layout and legacy-message decisions."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from core import phone_layout, phone_zone

ROOT = Path(__file__).resolve().parents[2]


def load_methods(path, class_name, names, env):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"), filename=path)
    cls_node = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == class_name
    )
    selected = [
        node for node in cls_node.body
        if isinstance(node, ast.FunctionDef) and node.name in names
    ]
    module = ast.Module(body=[ast.ClassDef(
        name=class_name, bases=[], keywords=[], body=selected, decorator_list=[]
    )], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = dict(env)
    exec(compile(module, path, "exec"), namespace)
    return namespace[class_name]


class MobilePolishDecisionTests(unittest.TestCase):
    def test_qt_mobile_page_excludes_layout_editor_and_adapts_connection_and_zone_widths(self):
        tree = ast.parse((ROOT / "win_app/mobile_page.py").read_text(encoding="utf-8"))
        cls_node = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "MobilePage")
        method_names = {node.name for node in cls_node.body if isinstance(node, ast.FunctionDef)}
        for removed in ("_adapt_profile_width", "_build_library", "_build_preview_controls", "_render_canvas", "_render_inspector"):
            self.assertNotIn(removed, method_names)
        self.assertIn("handle_legacy_message", method_names)

        card_layout_parents = []

        def card_layout(parent):
            card_layout_parents.append(parent)
            return Mock()

        cls = load_methods(
            "win_app/mobile_page.py",
            "MobilePage",
            {"_adapt_connection_width", "_adapt_zone_width", "_build_phone_zone", "handle_legacy_message"},
            {
                "QBoxLayout": SimpleNamespace(Direction=SimpleNamespace(LeftToRight="row", TopToBottom="column")),
                "Qt": SimpleNamespace(AlignmentFlag=SimpleNamespace(AlignLeft="left", AlignRight="right", AlignCenter="centre")),
                "phone_layout": phone_layout,
                "phone_zone": phone_zone,
                "QFrame": Mock(),
                "QLabel": Mock(),
                "QVBoxLayout": Mock(side_effect=lambda *_args: Mock()),
                "QGridLayout": Mock(),
                "widgets": SimpleNamespace(
                    label=Mock(side_effect=lambda *_args, **_kwargs: Mock()),
                    Switch=Mock(),
                    FormRow=Mock(side_effect=lambda label, control: SimpleNamespace(label=label, control=control)),
                    CardLayout=Mock(side_effect=card_layout),
                ),
                "combo": Mock(side_effect=lambda _name: Mock()),
                "_PhoneZonePreviewFrame": Mock(),
                "theme": Mock(),
                "tr": lambda value: value,
                "N_": lambda value: value,
            },
        )
        page = cls()
        page.connection_module = SimpleNamespace(
            layout=lambda: SimpleNamespace(contentsMargins=lambda: SimpleNamespace(left=lambda: 14, right=lambda: 14))
        )
        page.heading_title = SimpleNamespace(sizeHint=lambda: SimpleNamespace(width=lambda: 180))
        page.pair_button = SimpleNamespace(sizeHint=lambda: SimpleNamespace(width=lambda: 140))
        page.heading_scope = SimpleNamespace(
            sizeHint=lambda: SimpleNamespace(width=lambda: 100),
            setVisible=Mock(),
        )
        directions = []
        alignments = []
        page.heading_layout = SimpleNamespace(
            spacing=lambda: 10,
            direction=lambda: directions[-1] if directions else "row",
            setDirection=lambda d: directions.append(d),
            setAlignment=lambda _widget, align: alignments.append(align),
        )
        page._adapt_connection_width(280)
        self.assertEqual(directions[-1], "column")
        self.assertEqual(alignments[-1], "left")
        page.heading_scope.setVisible.assert_called_once_with(False)
        page.heading_scope.setVisible.reset_mock()
        page._adapt_connection_width(640)
        self.assertEqual(directions[-1], "row")
        self.assertEqual(alignments[-1], "right")
        page.heading_scope.setVisible.assert_called_once_with(True)

        page._phone_zone_config = {}
        page._fit_phone_zone_target = Mock()
        page.phone_zone_module = page._build_phone_zone()
        self.assertEqual(card_layout_parents, [page.phone_zone_module])
        grid = page.zone_controls_layout
        grid.setSpacing.assert_called_once_with(0)
        rows = [call.args[0] for call in grid.addWidget.call_args_list]
        self.assertIs(rows[0].control, page.phone_zone_enabled)
        self.assertEqual(len(page.zone_control_rows), 3)
        self.assertEqual(len(rows), 4)
        for row, (label, control) in zip(rows[1:], page.zone_control_rows):
            self.assertIs(row.label, label)
            self.assertIs(row.control, control)
            control.setMaximumWidth.assert_called_once_with(240)
            control.setMaximumWidth.reset_mock()
        grid.reset_mock()
        page.phone_zone_module.layout().contentsMargins.return_value = SimpleNamespace(
            left=lambda: 16, right=lambda: 20,
        )
        # Long screen names can use the row's available width. Short controls keep their cap.
        for width, screen_limit in ((260, 240), (360, 324), (720, 684)):
            page._adapt_zone_width(width)
            for _label, control in page.zone_control_rows:
                expected = screen_limit if control is page.phone_zone_screen else 240
                control.setMaximumWidth.assert_called_once_with(expected)
                control.setMaximumWidth.reset_mock()
            grid.addWidget.assert_not_called()
            grid.removeWidget.assert_not_called()

        page.phone_zone_well = object()
        page._adapt_zone_width(720)
        page.phone_zone_screen.setMaximumWidth.assert_not_called()
        page.phone_zone_position.setMaximumWidth.assert_called_once_with(240)
        page.phone_zone_size.setMaximumWidth.assert_called_once_with(240)

        request_id = "11111111-2222-4333-8444-555555555555"
        self.assertIsNone(page.handle_legacy_message("peer-1", {"type": "phone_layout_manifest", "request_id": request_id}))
        reply = page.handle_legacy_message("peer-1", {"type": "phone_layout_get", "request_id": request_id})
        self.assertEqual(reply["status"], "unsupported")

    def test_mac_mobile_page_excludes_layout_editor_and_handles_legacy_messages(self):
        tree = ast.parse((ROOT / "mac_app/mobile_page.py").read_text(encoding="utf-8"))
        class_names = {node.name for node in tree.body if isinstance(node, ast.ClassDef)}
        self.assertNotIn("_Canvas", class_names)
        self.assertNotIn("_ChordButton", class_names)
        self.assertNotIn("_DragButton", class_names)
        cls_node = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "MobilePage")
        method_names = {node.name for node in cls_node.body if isinstance(node, ast.FunctionDef)}
        for removed in ("_render_context", "_render_library", "_render_inspector", "_render_footer", "edit", "select"):
            self.assertNotIn(removed, method_names)
        self.assertIn("handle_legacy_message", method_names)

        cls = load_methods(
            "mac_app/mobile_page.py",
            "MobilePage",
            {"handle_legacy_message", "reflow", "_available_width", "refresh"},
            {
                "AppKit": SimpleNamespace(
                    NSUserInterfaceLayoutOrientationVertical="vertical",
                    NSUserInterfaceLayoutOrientationHorizontal="horizontal",
                    NSLayoutAttributeLeading="leading",
                    NSLayoutAttributeCenterY="centerY",
                ),
                "phone_layout": phone_layout,
                "tr": lambda value: value,
            },
        )
        page = cls()
        page.app = SimpleNamespace(capability_ledgers={})
        size = SimpleNamespace(width=360)
        page.view = SimpleNamespace(bounds=lambda: SimpleNamespace(size=size))
        # Grouped pages read inset view bounds (2a3c9d6df). This page uses its outer width.
        inset = SimpleNamespace(size=SimpleNamespace(width=320))
        inset_view = SimpleNamespace(bounds=lambda: inset)
        page.download_layout = SimpleNamespace(view=inset_view, update_orientation=Mock())
        page.pairing_layout = SimpleNamespace(view=inset_view, update_orientation=Mock())
        orientations = []
        page.pairing_actions = SimpleNamespace(bounds=inset_view.bounds, setOrientation_=orientations.append)
        page.pair_row = SimpleNamespace(bounds=inset_view.bounds, setOrientation_=Mock(), setAlignment_=Mock())
        page.mobile_unlocked = False
        page._wide = False
        page._phone_zone_signature = "cached"
        page._render_phone_zone = Mock()
        page._render_shortcuts = Mock()
        page.reflow()
        self.assertEqual(orientations[-1], "vertical")
        page.download_layout.update_orientation.assert_called_once_with(360)
        page.pairing_layout.update_orientation.assert_called_once_with(360)
        page.pair_row.setOrientation_.assert_called_once_with("vertical")
        page.pair_row.setAlignment_.assert_called_once_with("leading")
        page.download_layout.update_orientation.reset_mock()
        page.pairing_layout.update_orientation.reset_mock()
        page.pair_row.setOrientation_.reset_mock()
        page.pair_row.setAlignment_.reset_mock()
        size.width = 720
        page.reflow()
        self.assertEqual(orientations[-1], "horizontal")
        page.download_layout.update_orientation.assert_called_once_with(720)
        page.pairing_layout.update_orientation.assert_called_once_with(720)
        page.pair_row.setOrientation_.assert_called_once_with("horizontal")
        page.pair_row.setAlignment_.assert_called_once_with("centerY")
        self.assertEqual(page._phone_zone_signature, "cached")
        page._render_phone_zone.assert_not_called()

        # State refresh owns zone rendering; resizing preserves its cached controls.
        page._render_shortcuts.reset_mock()
        page._refresh_pairing_cards = Mock()
        page.download_view = SimpleNamespace(setHidden_=Mock())
        page.phone_list = SimpleNamespace(setHidden_=Mock(), arrangedSubviews=lambda: [])
        page.phones_section = SimpleNamespace(
            head=SimpleNamespace(setHidden_=Mock()),
            body=SimpleNamespace(),
            header=SimpleNamespace(setHidden_=Mock()),
            rule=SimpleNamespace(setHidden_=Mock()),
            rows=object(),
            view=object(),
        )
        page.phones_section.body = page.phones_section.rows
        page.pair_row.superview = lambda: page.phones_section.body
        page.pair_button = SimpleNamespace(set_title=Mock())
        page.pair_hint = SimpleNamespace(view=SimpleNamespace(setHidden_=Mock()))
        page.zone_section = SimpleNamespace(view=SimpleNamespace(setHidden_=Mock()))
        page.refresh()
        page._refresh_pairing_cards.assert_called_once_with()
        page.phones_section.header.setHidden_.assert_called_once_with(True)
        page.phones_section.rule.setHidden_.assert_called_once_with(True)
        page._render_phone_zone.assert_called_once_with()
        page._render_shortcuts.assert_called_once_with()

        request_id = "11111111-2222-4333-8444-555555555555"
        self.assertIsNone(page.handle_legacy_message("peer-1", {"type": "phone_layout_changed"}))
        reply = page.handle_legacy_message("peer-1", {"type": "phone_layout_put", "request_id": request_id})
        self.assertEqual(reply["status"], "unsupported")


if __name__ == "__main__":
    unittest.main()
