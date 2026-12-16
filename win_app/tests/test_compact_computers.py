"""U5: real Qt computer rows, synthetic settings, offscreen only."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QBoxLayout, QFrame, QMessageBox, QStyle, QStyleOptionComboBox, QWidget
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings
import machines_win
from render_artefacts import head_sha, render_output
import theme
import widgets
from grouped_settings import ChildWell, OptionRow, StatusPill

RENDER_ROOT = os.environ.get('BEAMER_TEST_RENDER_ROOT')
OUT = Path(RENDER_ROOT) if RENDER_ROOT else None


class CompactComputersTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def test_wrapped_computer_actions_do_not_overlap_at_minimum_width(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        window = SyntheticWindow(write_synthetic_settings(Path(folder.name)))
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        self.addCleanup(window.server.stop)
        window.refresh_timer.stop()
        window.full_screen_timer.stop()
        window._select_page('computers')
        window.show()
        row = next(iter(window.machines.rows.values()))
        self.assertFalse(row.more.is_open)
        self.assertFalse(row.facts.isVisibleTo(row))
        self.assertFalse(window.connection_more.is_open)
        self.assertFalse(window.port_entry.isVisibleTo(window))
        self.assertTrue(window.hide_switch.isVisibleTo(window))
        row.more.set_open(True)
        QTest.qWait(250)
        for appearance in ('dark', 'light'):
            window._apply_appearance(appearance)
            for width in (900, 480, 640, 900):
                with self.subTest(appearance=appearance, width=width):
                    window.resize(width, 700)
                    for _ in range(8):
                        self.app.processEvents()
                    forms = row.findChildren(widgets.FormRow)
                    for form in forms:
                        if not form.isVisibleTo(row):
                            continue
                        self.assertGreaterEqual(form.width(), form.minimumSizeHint().width())
                    wells = [form.holder for form in forms if form.isVisibleTo(row)]
                    wells.extend(option.control for option in row._toggles.rows
                                 if option.isVisibleTo(row))
                    self.assertTrue(wells)
                    for well in wells:
                        self.assertGreater(well.width(), 0)
                        self.assertGreater(well.height(), 0)
                        rect = well.rect()
                        rect.moveTopLeft(well.mapTo(row, QPoint()))
                        self.assertTrue(row.rect().contains(rect), (width, rect, row.rect()))
                        for action in (row.send_input, row.left_out, row.remove_button):
                            if not action.isVisibleTo(row) or well.isAncestorOf(action):
                                continue
                            action_rect = action.rect()
                            action_rect.moveTopLeft(action.mapTo(row, QPoint()))
                            self.assertFalse(rect.intersects(action_rect),
                                             (width, rect, action_rect, action.text()))

    def test_dormant_computer_actions_fit_available_column(self):
        from peers_view import PeerState
        app = self.app
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        window = SyntheticWindow(write_synthetic_settings(Path(folder.name)))
        try:
            window.refresh_timer.stop()
            window.full_screen_timer.stop()
            window._select_page('computers')
            window.show()
            for _ in range(8):
                app.processEvents()
            row = next(iter(window.machines.rows.values()))
            row.refresh({**row._entry, 'send': True, 'allow_drive': False,
                         'dormant': True, 'dormant_reason': 'forgotten'},
                        'Synthetic computer', PeerState('amber', 'Needs re-pair',
                        'The other machine no longer has this pairing.'), 'Windows')
            self.assertTrue(row.repair_button.isVisibleTo(row))
            self.assertTrue(row.detail.isVisibleTo(row))
            row.more.set_open(True)
            QTest.qWait(250)
            for width in (640, 720, 760, 800, 900, 1100):
                with self.subTest(width=width):
                    window.resize(width, 700)
                    for _ in range(8):
                        app.processEvents()
                    self.assertTrue(row.repair_button.isVisible())
                    for child in (row.direction_choice, row.send_input, row.pin_address,
                                  row.left_out, row.remove_button, row.repair_button):
                        rect = child.rect()
                        rect.moveTopLeft(child.mapTo(row, QPoint()))
                        self.assertGreaterEqual(rect.left(), 0)
                        self.assertLessEqual(rect.right(), row.width(), repr((child, rect)))
                    option = QStyleOptionComboBox()
                    row.direction_choice.initStyleOption(option)
                    edit = row.direction_choice.style().subControlRect(
                        QStyle.ComplexControl.CC_ComboBox, option,
                        QStyle.SubControl.SC_ComboBoxEditField, row.direction_choice)
                    needed = row.direction_choice.fontMetrics().horizontalAdvance(row.direction_choice.currentText())
                    self.assertGreaterEqual(edit.width(), needed)
        finally:
            window.server.stop()
            window.close()
            window.deleteLater()
            app.processEvents()

    def test_computer_rows_render_and_fit(self):
        app = self.app
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        window = SyntheticWindow(write_synthetic_settings(Path(folder.name)))
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        self.addCleanup(window.server.stop)
        window.refresh_timer.stop()
        window.full_screen_timer.stop()
        window._select_page('computers')
        window.show()
        next(iter(window.machines.rows.values())).more.set_open(True)
        QTest.qWait(250)
        phase = os.environ.get('STUDY5_PHASE', 'after')
        if OUT is not None:
            OUT.mkdir(parents=True, exist_ok=True)
        for appearance in ('dark', 'light'):
            window._apply_appearance(appearance)
            for width, height in ((900, 700), (480, 300)):
                window.resize(width, height)
                for _ in range(8):
                    app.processEvents()
                row = next(iter(window.machines.rows.values()))
                row.set_response_metrics(4, 5, 1)
                if OUT is not None:
                    self.assertTrue(window.grab().save(str(OUT / f'{phase}-qt-{appearance}-{width}x{height}.png')))
                    self.assertTrue(row.grab().save(str(OUT / f'{phase}-qt-{appearance}-{width}x{height}-row.png')))
                print(f'{phase} Qt {appearance} {width}: row {row.size().toTuple()}', flush=True)
                if phase == 'after':
                    response = row.response_metrics
                    self.assertTrue(response.isVisibleTo(row))
                    self.assertGreater(response.width(), 0)
                    self.assertGreater(response.height(), 0)
                    self.assertTrue(row.disk.isVisibleTo(row))
                    self.assertGreater(row.disk.width(), 0)
                    self.assertGreater(row.disk.height(), 0)
                    self.assertIsInstance(row._toggles, ChildWell)
                    self.assertTrue(row._toggles.isVisibleTo(row))
                    self.assertEqual(row._toggles.property('grouped'), 'peer-well')
                    self.assertEqual(row._toggles.mapTo(row, QPoint()).x(), 0)
                    self.assertEqual(row._toggles.width(), row._toggle_inset.rect().width())
                    self.assertEqual([child.title.text() for child in row._toggles.rows[:3]],
                                     ['Allow connection', 'Keep saved address', 'Exclude from pointer crossings'])
                    for child in row._toggles.rows:
                        self.assertIsInstance(child, OptionRow)
                        if not child.isVisibleTo(row):
                            continue
                        self.assertGreaterEqual(child.height(), 48)
                        self.assertAlmostEqual(child.title.font().pixelSize(), theme.TYPE['child'], delta=.5)
                        self.assertTrue(child.control.isVisibleTo(row))
                        self.assertGreater(child.control.width(), 0)
                        self.assertGreater(child.control.height(), 0)
                        title = child.title.rect()
                        title.moveTopLeft(child.title.mapTo(child, QPoint()))
                        switch = child.control.rect()
                        switch.moveTopLeft(child.control.mapTo(child, QPoint()))
                        self.assertAlmostEqual(child.title.mapTo(row._toggles, QPoint()).x(), 40, delta=1)
                        if child.line.direction() == QBoxLayout.Direction.LeftToRight:
                            self.assertLessEqual(title.right(), switch.left())
                        else:
                            self.assertLess(title.bottom(), switch.top())
                        self.assertLessEqual(switch.right(), child.width() - 15)
                    self.assertTrue(row.state_pill.isHidden())
                    self.assertIsInstance(row.word_pill, StatusPill)
                    self.assertTrue(row.word_pill.isVisibleTo(row))
                    self.assertTrue(row.word_pill.isAncestorOf(row.word))
                    self.assertGreaterEqual(row.word_pill.width(), row.word.width() + 16)
                    self.assertGreaterEqual(row.word_pill.height(), row.word.height() + 6)
                    layout = row.layout()
                    items = [layout.itemAt(index) for index in range(layout.count())
                             if not layout.itemAt(index).isEmpty()]
                    natural_heights = [max(item.minimumSize().height(),
                                           item.heightForWidth(item.geometry().width())
                                           if item.hasHeightForWidth() else item.sizeHint().height())
                                       for item in items]
                    margins = layout.contentsMargins()
                    maximum = (sum(natural_heights) + layout.spacing() * max(0, len(items) - 1)
                               + margins.top() + margins.bottom())
                    self.assertLessEqual(row.height(), maximum + 2,
                                         (width, natural_heights, layout.spacing(), maximum))
                    for label in (row.name, row.word, row.where, row.detail,
                                  row.response_metrics, row.disk):
                        if not label.isVisibleTo(row):
                            continue
                        if label.wordWrap():
                            self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()),
                                                    label.text())
                        else:
                            shown = label.displayed_text() if isinstance(label, widgets.ElidingLabel) else label.text()
                            self.assertGreaterEqual(label.contentsRect().width(),
                                                    label.fontMetrics().horizontalAdvance(shown),
                                                    shown)
                    for child in row.findChildren(QWidget):
                        if not child.isVisibleTo(row):
                            continue
                        rect = child.rect()
                        rect.moveTopLeft(child.mapTo(row, QPoint()))
                        self.assertGreaterEqual(rect.left(), -1, (type(child), rect))
                        self.assertLessEqual(rect.right(), row.width(), (type(child), rect, row.width()))
                        self.assertGreaterEqual(rect.top(), -1, (type(child), rect))
                        self.assertLessEqual(rect.bottom(), row.height(), (type(child), rect, row.height()))

    def test_direction_and_actions_use_existing_callbacks(self):
        app = self.app
        callbacks = [Mock() for _ in range(5)]
        send_input = Mock()
        row = machines_win.PeerRow('synthetic', *callbacks, on_send_input=send_input)
        row.refresh(dict(port=24820, host='192.0.2.20', send=True, allow_drive=True), 'PC',
                    SimpleNamespace(tone='off', word='Waiting', detail='Waiting for PC.'), 'Windows')
        self.addCleanup(row.deleteLater)
        row.resize(640, 200)
        row.more.set_open(True)
        row.show()
        app.processEvents()
        self.assertTrue(hasattr(row, 'direction_choice'))
        QTest.keyClick(row.direction_choice, Qt.Key.Key_Down)
        callbacks[0].assert_called_with('synthetic', True)
        callbacks[1].assert_called_with('synthetic', False)
        QTest.keyClick(row.direction_choice, Qt.Key.Key_Down)
        QTest.keyClick(row.direction_choice, Qt.Key.Key_Down)
        callbacks[0].assert_called_with('synthetic', False)
        callbacks[1].assert_called_with('synthetic', False)
        with patch.object(QMessageBox, 'exec', lambda box: box.defaultButton().click()):
            QTest.mouseClick(row.remove_button, Qt.MouseButton.LeftButton)
        callbacks[4].assert_not_called()
        self.assertFalse(row.send_input.isEnabled())
        from peers_view import PeerState
        row.refresh(dict(id='synthetic-peer', port=24820, send=False, allow_drive=True, in_use=False),
                    'PC', PeerState('signal', 'Input here', 'Input is on PC.', True), 'Windows')
        self.assertTrue(row.send_input.isEnabled())
        self.assertEqual(row.send_input.text(), 'Bring input back')
        QTest.mouseClick(row.send_input, Qt.MouseButton.LeftButton)
        send_input.assert_called_once_with('synthetic-peer')

    def test_p2_computer_toggle_well_and_action_row_share_the_card_inset_at_minimum_and_large_sizes(self):
        callbacks = [Mock() for _ in range(5)]
        row = machines_win.PeerRow('synthetic', *callbacks, on_send_input=Mock())
        self.addCleanup(row.deleteLater)
        row.refresh(dict(port=24820, host='192.0.2.20', send=True, allow_drive=True), 'PC',
                    SimpleNamespace(tone='off', word='Waiting', detail='Waiting for PC.'), 'Windows')
        row.more.set_open(True)
        row.show()
        scenes = []
        for width in (491, 1227):
            with self.subTest(width=width):
                row.resize(width, 720)
                self.app.processEvents()
                toggles = row._toggles.geometry()
                inset = row._toggle_inset.rect()
                self.assertEqual(toggles.left(), 0, 'settings should use the peer-card content inset once')
                self.assertEqual(toggles.width(), inset.width(), 'nested wells must share the same trailing edge')
                actions = row._computer_actions.geometry()
                action_origin = row._computer_actions.mapTo(row, actions.topLeft())
                inset_origin = row._toggle_inset.mapTo(row, row._toggle_inset.rect().topLeft())
                self.assertLessEqual(abs(action_origin.x() - inset_origin.x()), 1,
                                     'peer actions and settings must start at the same card inset')
                self.assertLessEqual(abs(row._computer_actions.width() - row._toggle_inset.width()), 1,
                                     'peer actions and settings must end at the same card inset')
                image = row.grab().toImage()
                ink = sum(1 for y in range(image.height()) for x in range(image.width())
                          if image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 245)
                self.assertGreater(ink, 100, 'the aligned settings card and actions must render')
                scenes.append({"id": f"computer-inset-{width}", "containers": [
                    {"id": "toggle-well", "rect": [0, 0, row._toggle_inset.width(), row._toggle_inset.height()], "minInset": 0,
                     "texts": [{"id": "setting-label", "rect": [
                         row._toggles.rows[0].title.mapTo(row, QPoint()).x(),
                         row._toggles.rows[0].title.mapTo(row, QPoint()).y(),
                         row._toggles.rows[0].title.width(), row._toggles.rows[0].title.height()]}]},
                    {"id": "computer-actions", "rect": [action_origin.x(), action_origin.y(),
                     row._computer_actions.width(), row._computer_actions.height()], "minInset": 0,
                     "texts": [{"id": "send-input", "rect": [
                         row.send_input.mapTo(row, QPoint()).x() - action_origin.x(),
                         row.send_input.mapTo(row, QPoint()).y() - action_origin.y(),
                         row.send_input.width(), row.send_input.height()]}]},
                ]})
        output = render_output()
        output.mkdir(parents=True, exist_ok=True)
        sha = head_sha()
        (output / "p2-computer-inset-geometry.json").write_text(json.dumps({
            "version": 1, "source": {"sha": sha, "platform": "windows-qt", "units": "px"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
        }, indent=2) + "\n", encoding="utf-8")

    def test_p26_pairing_actions_and_first_peer_have_a_rendered_divider(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        window = SyntheticWindow(write_synthetic_settings(Path(folder.name)))
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        self.addCleanup(window.server.stop)
        window.refresh_timer.stop()
        window.full_screen_timer.stop()
        window._select_page('computers')
        window.resize(900, 700)
        window.show()
        self.app.processEvents()
        module = window.machines
        row = next(iter(module.rows.values()))
        scenes = []
        for width, height in ((480, 300), (1227, 1333)):
            with self.subTest(width=width, height=height):
                window.resize(width, height)
                self.app.processEvents()
                row_origin = row.mapTo(module, QPoint())
                actions_bottom = max(module.pair_button.geometry().bottom(),
                                     module.pair_nearby_button.geometry().bottom()) + 1
                image = module.grab().toImage().convertToFormat(QImage.Format.Format_ARGB32)
                target = QColor(theme.colour('rule'))
                counts = []
                for y in range(max(0, actions_bottom), min(row_origin.y(), image.height())):
                    counts.append(sum(1 for x in range(image.width())
                                      if max(abs(image.pixelColor(x, y).red() - target.red()),
                                             abs(image.pixelColor(x, y).green() - target.green()),
                                             abs(image.pixelColor(x, y).blue() - target.blue())) < 18))
                self.assertGreater(max(counts, default=0), image.width() * .45,
                                   'a rule must separate pairing actions from the first peer card')
                scenes.append({"id": f"pairing-divider-{width}x{height}", "containers": [{
                    "id": "computer-module", "rect": [0, 0, image.width(), image.height()], "minInset": 0,
                    "texts": [{"id": "peer-row", "rect": [row_origin.x(), row_origin.y(),
                               row.width(), row.height()]}],
                }]})
        output = render_output()
        output.mkdir(parents=True, exist_ok=True)
        sha = head_sha()
        (output / "p26-computer-divider-geometry.json").write_text(json.dumps({
            "version": 1, "source": {"sha": sha, "platform": "windows-qt", "units": "px"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
        }, indent=2) + "\n", encoding="utf-8")

    def test_remove_aligns_with_rename_in_the_card_header(self):
        row = machines_win.PeerRow('synthetic', *[Mock() for _ in range(5)], on_send_input=Mock())
        self.addCleanup(row.deleteLater)
        row.refresh(dict(id='synthetic-peer', port=24820, host='192.0.2.20', send=True, allow_drive=True),
                    'PC', SimpleNamespace(tone='off', word='Waiting', detail='Waiting for PC.'), 'Windows')
        row.more.set_open(True)
        row.show()
        scenes = []
        for width in (491, 1227):
            with self.subTest(width=width):
                row.resize(width, 720)
                self.app.processEvents()
                action = row._computer_actions
                action_frame = action.geometry()
                action_origin = action.mapTo(row, action_frame.topLeft())
                well = row._toggle_inset
                well_origin = well.mapTo(row, well.rect().topLeft())
                remove = row.remove_button.geometry()
                remove_origin = row.remove_button.mapTo(row, QPoint())
                rename_origin = row.rename_button.mapTo(row, QPoint())
                self.assertEqual(remove_origin.y(), rename_origin.y())
                self.assertGreaterEqual(remove_origin.x(), rename_origin.x() + row.rename_button.width())
                send = row.send_input.geometry()
                send_origin = row.send_input.mapTo(row, QPoint())
                self.assertLessEqual(abs(action_origin.x() - well_origin.x()), 1)
                self.assertLessEqual(abs(action.width() - well.width()), 1)
                self.assertLessEqual(remove_origin.x() + remove.width(), row.width(),
                                     'Remove must stay inside the rendered peer card')
                image = row.grab().toImage()
                ink = sum(1 for y in range(image.height()) for x in range(image.width())
                          if image.pixelColor(x, y).alpha() and image.pixelColor(x, y).lightness() < 245)
                self.assertGreater(ink, 100, 'the full peer action row must render')
                scenes.append({"id": f"peer-actions-{width}", "containers": [{
                    "id": "peer-actions", "rect": [action_origin.x(), action_origin.y(),
                               action.width(), action.height()], "minInset": 0,
                    "texts": [{"id": "send-input", "rect": [send_origin.x() - action_origin.x(),
                               send_origin.y() - action_origin.y(), send.width(), send.height()]}],
                }, {
                    "id": "peer-header", "rect": [0, 0, row.width(), row._name_line.height()],
                    "minInset": 0,
                    "texts": [{"id": "remove", "rect": [
                        remove_origin.x(), row.remove_button.y(), remove.width(), remove.height()]},
                              {"id": "rename", "rect": [
                        rename_origin.x(), row.rename_button.y(), row.rename_button.width(), row.rename_button.height()]}],
                }]})
        output = render_output()
        output.mkdir(parents=True, exist_ok=True)
        sha = head_sha()
        (output / "peer-card-geometry.json").write_text(json.dumps({
            "version": 1, "source": {"sha": sha, "platform": "windows-qt", "units": "px"},
            "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
        }, indent=2) + "\n", encoding="utf-8")


def kvm_state(name):
    from kvm_bridge_win import ServerState
    return ServerState[name]


class PairedListStateTests(unittest.TestCase):
    """The paired-computer row's state badge and the sidebar link read the same state."""

    LONG_NAME = "SYNTHETIC-WORKSTATION-0123456789-LONG-HOSTNAME.example.test"

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.window = SyntheticWindow(write_synthetic_settings(Path(folder.name)))
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)
        self.addCleanup(self.window.server.stop)
        self.window.refresh_timer.stop()
        self.window.full_screen_timer.stop()
        self.window._select_page("computers")
        self.window.show()
        self.row = next(iter(self.window.machines.rows.values()))

    def settle(self, width=None, height=700, appearance=None):
        if appearance:
            self.window._apply_appearance(appearance)
        if width:
            self.window.resize(width, height)
        for _ in range(8):
            self.app.processEvents()

    def describe(self, label="Synthetic workstation", **link):
        import peers_view
        args = dict(up=False, driving=False, input_there=False, kind="failed", status="", waking=False)
        args.update(link)
        return peers_view.describe(self.row._entry, label, **args)

    def show_state(self, state, label="Synthetic workstation", **fields):
        entry = {**self.row._entry, **fields}
        where = f"Windows · {entry.get('host', '')}" if entry.get("host") else "Windows"
        self.row.refresh(entry, label, state, where, hide_addresses=bool(fields.get("hide")))
        self.settle()

    def pill_fill(self, state):
        self.show_state(state)
        pill = self.row.word_pill
        image = pill.grab().toImage()
        return image.pixelColor(3, image.height() // 2).name()

    def test_waiting_linked_and_refused_badges_have_their_own_fill(self):
        refused = self.describe(kind="unauthenticated", status="Synthetic refusal.")
        for appearance in ("light", "dark"):
            with self.subTest(appearance=appearance):
                self.settle(640, appearance=appearance)
                waiting = self.pill_fill(self.describe())
                linked = self.pill_fill(self.describe(up=True))
                refused_fill = self.pill_fill(refused)
                self.assertEqual(len({waiting, linked, refused_fill}), 3, (waiting, linked, refused_fill))
                palette = theme.P
                self.assertEqual(linked, palette["signal_dim"])
                self.assertEqual(waiting, palette["well"])
                self.assertNotIn(refused_fill, (palette["signal_dim"], palette["well"]))
                self.show_state(self.describe())
                self.assertEqual(self.row.word_pill.property("tone"), "off")
                self.assertEqual(self.row.word.palette().windowText().color().name(), palette["ink_2"])
                self.show_state(self.describe(up=True))
                self.assertEqual(self.row.word.palette().windowText().color().name(), palette["ink"])

    def test_the_refusal_sentence_sits_directly_under_the_status_line(self):
        refused = self.describe(kind="unauthenticated", status="Synthetic refusal: the other computer rejected this one.")
        for appearance in ("light", "dark"):
            for width in (640, 984, 1227, 1840):
                with self.subTest(appearance=appearance, width=width):
                    self.settle(width, 800, appearance)
                    self.show_state(refused)
                    self.settle()
                    detail, pill = self.row.detail, self.row.word_pill
                    self.assertTrue(detail.isVisibleTo(self.row))
                    status_bottom = max(pill.mapTo(self.row, pill.rect().bottomLeft()).y(),
                                        self.row.name.mapTo(self.row, self.row.name.rect().bottomLeft()).y())
                    gap = detail.mapTo(self.row, detail.rect().topLeft()).y() - status_bottom
                    self.assertGreaterEqual(gap, 0)
                    self.assertLessEqual(gap, 12, gap)
                    self.row.more.set_open(True)
                    self.settle()
                    toggles = self.row._toggle_inset.mapTo(self.row, self.row._toggle_inset.rect().topLeft()).y()
                    self.assertLess(detail.mapTo(self.row, detail.rect().bottomLeft()).y(), toggles)

    def test_a_long_computer_name_is_not_repeated_in_the_settings_help(self):
        refused = self.describe(self.LONG_NAME, kind="unauthenticated", status=f"{self.LONG_NAME} refused this computer.")
        for in_use in (True, False):
            for width in (640, 984):
                with self.subTest(in_use=in_use, width=width):
                    self.settle(width, 800)
                    self.show_state(refused, self.LONG_NAME, in_use=in_use)
                    self.assertIn(self.LONG_NAME, self.row.name.text())
                    help_text = self.row._in_use_note.text()
                    self.assertTrue(help_text)
                    self.assertNotIn(self.LONG_NAME, help_text)
                    self.assertNotIn(self.LONG_NAME, self.row.in_use.toolTip())

    def test_a_long_unbroken_hostname_stays_on_one_elided_line_in_the_sidebar(self):
        sidebar = self.window.sidebar
        for appearance in ("light", "dark"):
            for width in (640, 680, 984, 1227, 1840):
                with self.subTest(appearance=appearance, width=width):
                    self.settle(width, 800, appearance)
                    sidebar.set_link("signal", "Connected", self.LONG_NAME, 12, True)
                    self.settle()
                    peer = sidebar.link_peer
                    if width < 680:
                        self.assertTrue(peer.isHidden())
                    else:
                        metrics = peer.fontMetrics()
                        self.assertNotIn("\n", peer.text())
                        self.assertIn("…", peer.text())
                        self.assertLessEqual(metrics.horizontalAdvance(peer.text()), peer.width())
                        self.assertLessEqual(peer.height(), metrics.lineSpacing())
                    self.assertEqual(peer.toolTip(), self.LONG_NAME)
                    self.assertEqual(peer.accessibleName(), self.LONG_NAME)

    def test_the_sidebar_and_the_rows_read_the_same_link_state(self):
        window, sidebar = self.window, self.window.sidebar
        for hidden in (False, True):
            for online in (True, False):
                for width in (640, 984):
                    with self.subTest(hidden=hidden, online=online, width=width), \
                            patch.object(window, "_hide_addresses", lambda hidden=hidden: hidden), \
                            patch.object(window.sender.links, "up", lambda _peer, online=online: online):
                        self.settle(width, 800)
                        window._refresh_response_time(kvm_state("WAITING"), "amber")
                        window._set_machine_peers(window._peer_entries)
                        self.settle()
                        words = {row.word.text() for row in window.machines.rows.values()}
                        self.assertEqual(words, {"Linked" if online else "Waiting"})
                        self.assertEqual(sidebar.link_word.text(), "Connected" if online else "Waiting")

    def test_hidden_addresses_hide_the_port_with_the_address(self):
        offline = self.describe()
        for width in (640, 984):
            with self.subTest(width=width):
                self.settle(width, 800)
                port = str(self.row._entry["port"])
                self.row.refresh({**self.row._entry}, "Computer 2", offline, "Windows", hide_addresses=True)
                self.settle()
                self.assertNotIn(port, self.row.facts.text())
                self.assertNotIn("port", self.row.facts.text())
                self.row.refresh({**self.row._entry}, "Synthetic workstation", offline,
                                 "Windows · 192.0.2.7", hide_addresses=False)
                self.settle()
                self.assertIn(f"port {port}", self.row.facts.text())
