import gc
import json
import os
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from PySide6.QtCore import QCoreApplication, QEvent, Qt, QPoint, QSize
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from actions_on_fixture import actions_on_for
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings
import theme
import widgets

RENDER_ROOT = os.environ.get('BEAMER_SEARCH_RENDER_OUT')
OUT = Path(RENDER_ROOT) if RENDER_ROOT else None


class SettingsSearchTests(unittest.TestCase):
    def setUp(self):
        actions_on_for(self, "test_inline_search_results_reveal_and_focus_the_actual_control")
        self.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        self.addCleanup(self.app.setFont, self.app.font())
        self.app.setFont(theme.font(theme.TYPE['body']))
        self.folder = tempfile.TemporaryDirectory()
        self.window = SyntheticWindow(write_synthetic_settings(Path(self.folder.name)))
        self.window._select_page('overview')
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window.show()
        self.settle()
        # Model focus inside Qt while the fixture stays hidden from the desktop.
        QApplication.setActiveWindow(self.window)
        self.settle()

    def settle(self):
        for _ in range(8):
            self.app.processEvents()

    def tearDown(self):
        self.window.server.stop()
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.settle()
        self.folder.cleanup()

    def test_render_matrix(self):
        if OUT is not None:
            OUT.mkdir(parents=True, exist_ok=True)
        phase = os.environ.get('BEAMER_SEARCH_PHASE', 'after')
        import motion
        no_motion = patch.object(motion, 'reduced', return_value=True)
        no_motion.start()
        self.addCleanup(no_motion.stop)
        minimum = self.window.minimumSize()
        for appearance in ('dark', 'light'):
            for size, dimensions in (('normal', (900, 700)), ('minimum', (minimum.width(), minimum.height()))):
                self.window._apply_appearance(appearance)
                self.window.resize(*dimensions)
                self.window._select_page('app')
                self.settle()
                if phase == 'after':
                    search = self.window.settings_filter
                    self.window._select_page('overview')
                    search.set_query('listening port')
                    self.settle()
                    self.assertTrue(search.matches)
                    self.assertTrue(search.active_field().isVisible())
                    rect = search.active_field().rect()
                    rect.moveTopLeft(search.active_field().mapTo(self.window, QPoint()))
                    self.assertTrue(self.window.rect().contains(rect), rect)
                if OUT is not None:
                    self.assertTrue(self.window.grab().save(str(OUT / f'qt-{phase}-{size}-{appearance}.png')))
                if phase == 'after':
                    search.open_result(search.matches[0])
                    self.assertNotEqual(self.window.stack.currentWidget(), search.results)

    def test_keyboard_search_jump_and_escape(self):
        search = self.window.settings_filter
        QTest.keyClick(self.window, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        self.settle()
        self.assertTrue(search.active_field().hasFocus())
        self.assertEqual(search.active_field().accessibleName(), 'Search all settings')
        QTest.keyClicks(search.active_field(), 'listening port')
        self.settle()
        self.assertEqual(search.query, 'listening port')
        self.assertTrue(search.matches)
        for query in ('Clipboard', 'Shake', 'Address', 'ctrl+alt+shift+h'):
            self.window._select_page('overview')
            search.set_query(query)
            self.assertTrue(search.matches, query)
            QTest.keyClick(search.active_field(), Qt.Key.Key_Return)
            self.settle()
            self.assertEqual(search.query, query)
            self.assertNotEqual(self.window.stack.currentWidget(), search.results)
        self.window._select_page('overview')
        search.set_query('no-such-setting-xyz')
        self.assertFalse(search.matches)
        self.assertIn('No settings match', search.status.text())
        QTest.keyClick(search.active_field(), Qt.Key.Key_Escape)
        self.assertEqual(search.query, '')

    def test_page_search_aligns_with_the_content_column_at_minimum_and_large_sizes(self):
        from PySide6.QtCore import QPoint

        scenes = []
        for size in ((982, 866), (1227, 1333)):
            with self.subTest(size=size):
                self.window.resize(*size)
                self.window._select_page('computers')
                self.settle()
                search = self.window.settings_filter
                column = self.window.stack.widget(self.window._page_indexes['computers']).column_fit.column
                pane = search.holders[0].parentWidget()
                field_rect = search.active_field().rect()
                field_rect.moveTopLeft(search.active_field().mapTo(pane, QPoint()))
                column_rect = column.rect()
                column_rect.moveTopLeft(column.mapTo(pane, QPoint()))
                self.assertAlmostEqual(field_rect.left(), column_rect.left(), delta=1,
                                       msg=f'field={field_rect}, holder={search.holders[0].geometry()}, '
                                           f'holder_global={search.holders[0].mapToGlobal(QPoint())}, '
                                           f'column={column_rect}, pane={pane.geometry()}')
                pixels = search.active_field().grab().toImage()
                background = pixels.pixelColor(0, 0)
                ink = sum(1 for y in range(pixels.height()) for x in range(pixels.width())
                          if pixels.pixelColor(x, y) != background)
                self.assertGreater(ink, 10, "the aligned search field must render text and control pixels")
                scenes.append({"id": f"settings-search-{size[0]}x{size[1]}", "containers": [{
                    "id": "settings-pane", "rect": [0, 0, pane.width(), pane.height()], "minInset": 0,
                    "texts": [
                        {"id": "search-field", "rect": [field_rect.x(), field_rect.y(), field_rect.width(), field_rect.height()], "group": "leading-edge"},
                        {"id": "page-content", "rect": [column_rect.x(), column_rect.y(), column_rect.width(), column_rect.height()], "group": "leading-edge"},
                    ],
                }]})
        output = os.environ.get("BEAMER_PAIRUI_RENDERS")
        if output:
            output = Path(output)
            output.mkdir(parents=True, exist_ok=True)
            sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parents[2],
                                 check=True, capture_output=True, text=True).stdout.strip()
            (output / "settings-search-geometry.json").write_text(json.dumps({
                "version": 1, "source": {"sha": sha, "platform": "windows-qt", "units": "px"},
                "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
            }, indent=2), encoding="utf-8")

    def test_p22_settings_sharing_link_ink_aligns_with_its_card_text(self):
        scenes = []
        module = self.window.machine_name_module
        link = next(button for button in module.findChildren(widgets.ActionButton)
                    if button.property('settings_link') and button.text().startswith('Manage settings sharing'))
        title = self.window.own_name_label

        def rendered_ink_bounds(widget, colour_name):
            image = widget.grab().toImage()
            target = QColor(theme.colour(colour_name))
            points = []
            for x in range(image.width()):
                for y in range(image.height()):
                    pixel = image.pixelColor(x, y)
                    distance = (abs(pixel.red() - target.red()) + abs(pixel.green() - target.green())
                                + abs(pixel.blue() - target.blue()))
                    if distance < 75:
                        points.append((x, y))
            self.assertTrue(points, f'{widget.text() if hasattr(widget, "text") else widget} paints text')
            left = min(point[0] for point in points)
            top = min(point[1] for point in points)
            right = max(point[0] for point in points) + 1
            bottom = max(point[1] for point in points) + 1
            return left, top, right - left, bottom - top

        for appearance in ('dark', 'light'):
            self.window._apply_appearance(appearance)
            for size, dimensions in (('minimum', self.window.minimumSize()), ('large', QSize(1227, 1333))):
                with self.subTest(appearance=appearance, size=size):
                    self.window.resize(dimensions)
                    self.window._select_page('computers')
                    self.settle()
                    self.assertTrue(link.isVisible())
                    self.assertTrue(title.isVisible())
                    link_ink = rendered_ink_bounds(link, 'ink_2')
                    title_ink = rendered_ink_bounds(title, 'ink')
                    link_left = link.mapTo(self.window, QPoint(link_ink[0], link_ink[1])).x()
                    title_left = title.mapTo(self.window, QPoint(title_ink[0], title_ink[1])).x()
                    title_origin = title.mapTo(module, QPoint(title_ink[0], title_ink[1]))
                    link_origin = link.mapTo(module, QPoint(link_ink[0], link_ink[1]))
                    scenes.append({"id": f"settings-link-{size}-{appearance}", "containers": [{
                        "id": "this-computer-card", "rect": [0, 0, module.width(), module.height()], "minInset": 0,
                        "texts": [
                            {"id": "card-title", "rect": [title_origin.x(), title_origin.y(),
                             title_ink[2], title_ink[3]], "group": "leading-edge"},
                            {"id": "sharing-link", "rect": [link_origin.x(), link_origin.y(),
                             link_ink[2], link_ink[3]], "group": "leading-edge"},
                        ],
                    }]})
                    self.assertLessEqual(abs(link_left - title_left), 1,
                                         f'rendered link={link_left}, card text={title_left}')
        output = os.environ.get('BEAMER_PAIRUI_RENDERS')
        if output:
            output = Path(output)
            output.mkdir(parents=True, exist_ok=True)
            sha = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=Path(__file__).resolve().parents[2],
                                 check=True, capture_output=True, text=True).stdout.strip()
            (output / 'p22-settings-link-geometry.json').write_text(json.dumps({
                "version": 1, "source": {"sha": sha, "platform": "windows-qt", "units": "px"},
                "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
            }, indent=2), encoding='utf-8')

    def test_p10_local_computer_heading_distinguishes_the_named_computer_card(self):
        section = next(panel for panel in self.window.remaining_panels['computers']
                       if panel.isAncestorOf(self.window.machine_name_module))
        heading = section.title
        scenes = []
        for size, dimensions in (('minimum', self.window.minimumSize()), ('large', QSize(1227, 1333))):
            with self.subTest(size=size):
                self.window.resize(dimensions)
                self.window._select_page('computers')
                self.settle()
                expected = 'This computer' if sys.platform.startswith('linux') else 'This PC'
                self.assertEqual(heading.text(), expected)
                self.assertTrue(self.window.own_name_label.text().strip())
                self.assertNotEqual(heading.text(), self.window.own_name_label.text())
                image = heading.grab().toImage()
                background = image.pixelColor(0, 0)
                ink = sum(1 for y in range(image.height()) for x in range(image.width())
                          if image.pixelColor(x, y) != background)
                self.assertGreater(ink, 20, 'the distinct computer heading must paint')
                point = heading.mapTo(self.window, QPoint())
                scenes.append({"id": f"local-computer-heading-{size}", "containers": [{
                    "id": "computers-page", "rect": [0, 0, self.window.width(), self.window.height()],
                    "minInset": 0,
                    "texts": [{"id": "this-computer-heading", "rect": [point.x(), point.y(),
                        heading.width(), heading.height()]}],
                }]})
        output = os.environ.get('BEAMER_PAIRUI_RENDERS')
        if output:
            output = Path(output)
            output.mkdir(parents=True, exist_ok=True)
            sha = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=Path(__file__).resolve().parents[2],
                                 check=True, capture_output=True, text=True).stdout.strip()
            (output / 'p10-local-computer-heading-geometry.json').write_text(json.dumps({
                "version": 1, "source": {"sha": sha, "platform": "windows-qt", "units": "px"},
                "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
            }, indent=2), encoding='utf-8')

    def test_p23_same_names_switch_aligns_with_the_peer_toggle_column(self):
        scenes = []
        name_switch = self.window.same_switches['names']
        peer = next(iter(self.window.machines.rows.values()))
        peer_switch = peer._toggles.rows[0].control
        for size, dimensions in (('minimum', self.window.minimumSize()), ('large', QSize(1227, 1333))):
            with self.subTest(size=size):
                self.window.resize(dimensions)
                self.window._select_page('computers')
                self.settle()
                name_image = name_switch.grab().toImage()
                peer_image = peer_switch.grab().toImage()
                name_ink = sum(1 for y in range(name_image.height()) for x in range(name_image.width())
                               if name_image.pixelColor(x, y).alpha())
                peer_ink = sum(1 for y in range(peer_image.height()) for x in range(peer_image.width())
                               if peer_image.pixelColor(x, y).alpha())
                self.assertGreater(name_ink, 10, 'Same names must paint its switch')
                self.assertGreater(peer_ink, 10, 'the peer row must paint its switch')
                name_origin = name_switch.mapTo(self.window, QPoint())
                peer_origin = peer_switch.mapTo(self.window, QPoint())
                scenes.append({"id": f"peer-toggle-column-{size}", "containers": [{
                    "id": "computers-page", "rect": [0, 0, self.window.width(), self.window.height()],
                    "minInset": 0,
                    "texts": [
                        {"id": "same-names-switch", "rect": [name_origin.x(), name_origin.y(),
                            name_switch.width(), name_switch.height()], "group": "toggle-column"},
                        {"id": "peer-switch", "rect": [peer_origin.x(), peer_origin.y(),
                            peer_switch.width(), peer_switch.height()], "group": "toggle-column"},
                    ],
                }]})
                self.assertLessEqual(abs(name_origin.x() - peer_origin.x()), 1,
                                     f'rendered switches differ: names={name_origin.x()}, peer={peer_origin.x()}')
        output = os.environ.get('BEAMER_PAIRUI_RENDERS')
        if output:
            output = Path(output)
            output.mkdir(parents=True, exist_ok=True)
            sha = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=Path(__file__).resolve().parents[2],
                                 check=True, capture_output=True, text=True).stdout.strip()
            (output / 'p23-toggle-column-geometry.json').write_text(json.dumps({
                "version": 1, "source": {"sha": sha, "platform": "windows-qt", "units": "px"},
                "expectedScenes": [scene["id"] for scene in scenes], "scenes": scenes,
            }, indent=2), encoding='utf-8')

    def test_content_row_keyboard_activation_preserves_window_key_handler(self):
        from grouped_settings import OptionRow

        search = self.window.settings_filter
        ledger = self.window._page_ledgers['features']
        row, cap = next((row, cap) for row, cap in ledger._records
                        if isinstance(row, OptionRow) and row.control is None)
        self.assertIsInstance(row, OptionRow)
        self.assertIsNone(row.control)
        handler = type(self.window).keyPressEvent
        references = sys.getrefcount(handler)
        self.window._select_page('overview')
        search.set_query(cap.title)
        index = next(index for index, entry in enumerate(search.matches)
                     if entry.page == 'features' and entry.key == cap.key)
        search.list.setCurrentRow(index)
        QTest.keyClick(search.list, Qt.Key.Key_Return)
        self.settle()
        self.assertEqual(search.query, cap.title)
        self.assertEqual(self.window._page, 'features')
        self.assertFalse(row.visibleRegion().isEmpty())
        self.assertEqual(sys.getrefcount(handler), references)
        gc.collect()

    def test_resize_keeps_filter_keyboard_focus(self):
        search = self.window.settings_filter
        self.window.resize(900, 700)
        self.settle()
        search.focus()
        QTest.keyClicks(search.active_field(), 'wake')
        for size in ((480, 300), (900, 700)):
            self.window.resize(*size)
            self.settle()
            self.assertTrue(search.active_field().hasFocus())
            QTest.keyClicks(self.app.focusWidget(), 'x')
        self.assertEqual(search.query, 'wakexx')

    def test_resize_preserves_selection_without_taking_focus_from_results(self):
        search = self.window.settings_filter
        self.window.resize(900, 700)
        self.settle()
        search.focus()
        self.window._select_page('overview')
        search.set_query('wake')
        search.active_field().setSelection(3, -1)
        for size in ((480, 300), (900, 700)):
            self.window.resize(*size)
            self.settle()
            self.assertTrue(search.active_field().hasFocus())
            self.assertEqual(search.active_field().selectedText(), 'k')
            self.assertEqual(search.active_field().cursorPosition(), 2)
        search.list.setFocus()
        self.window.resize(480, 300)
        self.settle()
        self.assertTrue(search.list.hasFocus())

    def test_inline_search_results_reveal_and_focus_the_actual_control(self):
        self.enterContext(patch('motion.reduced', return_value=True))
        self.window.tray_switch.setEnabled(True)
        self.window.resize(480, 300)
        self.settle()
        search = self.window.settings_filter
        destinations = {
            'features': ('modifiers', 'ignored-inputs', 'idle-pointer', 'media-keys', 'beam-draft'),
            'design': ('effect-pace',),
            'app': ('appearance', 'tray', 'updates', 'support', 'language'),
        }
        for page, keys in destinations.items():
            ledger = self.window._page_ledgers[page]
            for key in keys:
                with self.subTest(page=page, key=key):
                    item, cap = next((item, cap) for item, cap in ledger._records if cap.key == key)
                    self.window._select_page('overview')
                    search.set_query(cap.title)
                    if key == 'idle-pointer':
                        from feature_ledger import is_available
                        if not is_available(cap.controls):
                            self.assertFalse(any(entry.page == page and entry.key == key
                                                 for entry in search.matches))
                            continue
                    index = next(i for i, entry in enumerate(search.matches)
                                 if entry.page == page and entry.key == key)
                    search.list.setCurrentRow(index)
                    QTest.keyClick(search.list, Qt.Key.Key_Return)
                    QTest.qWait(250)
                    self.settle()
                    header = ledger.register.itemWidget(item, 0) if hasattr(ledger, 'register') else item
                    control = getattr(header, 'control', None) or cap.controls
                    self.assertEqual(self.window._page, page)
                    self.assertFalse(control.visibleRegion().isEmpty(), key)
                    focus = self.app.focusWidget()
                    self.assertTrue(focus is control or control.isAncestorOf(focus), repr(focus))
                    if key == 'effect-pace':
                        QTest.qWait(250)
                        self.settle()
                        self.assertFalse(control.visibleRegion().isEmpty(), key)
                        self.assertTrue(control.isAncestorOf(self.app.focusWidget()))
                        for slider in (self.window.length_choice.slider, self.window.size_choice.slider):
                            self.assertTrue(control.isAncestorOf(slider))
                            self.assertTrue(slider.isVisibleTo(control))
                        self.window._select_page('overview')
                        search.set_query('depth')
                        self.assertTrue(any(entry.page == page and entry.key == key
                                            for entry in search.matches))
                    elif key == 'updates':
                        self.assertTrue(self.window.updates_switch.isVisibleTo(control))
                        self.assertTrue(self.window.check_updates_button.isVisibleTo(control))

    def test_language_search_reveals_control_from_initial_page(self):
        self.enterContext(patch('motion.reduced', return_value=True))
        self.window.resize(480, 300)
        self.settle()
        search = self.window.settings_filter
        search.focus()
        self.window._select_page('overview')
        search.set_query('Language')
        self.assertEqual((search.matches[0].page, search.matches[0].key), ('app', 'language'))
        QTest.keyClick(search.active_field(), Qt.Key.Key_Return)
        QTest.qWait(250)
        self.settle()
        ledger = self.window._page_ledgers['app']
        item = next(item for item, cap in ledger._records if cap.key == 'language')
        control = self.window.language_choice
        self.assertFalse(control.visibleRegion().isEmpty())
        self.assertIs(self.app.focusWidget(), control)

    def test_resize_preserves_a_supplementary_unicode_selection(self):
        search = self.window.settings_filter
        self.window.resize(900, 700)
        self.settle()
        search.focus()
        self.window._select_page('overview')
        search.set_query('a\U00010400b')
        search.active_field().setSelection(3, -2)
        self.window.resize(480, 300)
        self.settle()
        self.assertEqual(search.active_field().selectedText(), '\U00010400')
        self.assertEqual(search.active_field().cursorPosition(), 1)
        QTest.keyClicks(search.active_field(), 'x')
        self.assertEqual(search.query, 'axb')

    def test_disabled_result_reveals_its_owning_section(self):
        search = self.window.settings_filter
        self.window.resize(480, 300)
        self.settle()
        self.window.tray_switch.setEnabled(False)
        search.focus()
        self.window._select_page('overview')
        search.set_query('system tray')
        entry = next(entry for entry in search.matches if entry.page == 'app' and entry.key == 'tray')
        search.open_result(entry)
        QTest.qWait(250)
        self.settle()
        ledger = self.window._page_ledgers['app']
        self.assertFalse(self.window.tray_switch.isEnabled())
        target = ledger._search_targets['tray']
        highlighted = search.highlighted[0]
        self.assertFalse(self.window.tray_switch.visibleRegion().isEmpty(),
                         dict(target=type(target).__name__, control=type(getattr(target, 'control', None)).__name__,
                              target_rect=target.geometry().getRect(), tray=self.window.tray_switch.geometry().getRect(),
                              tray_parent=self.window.tray_switch.parentWidget().geometry().getRect(),
                              highlight=(type(highlighted).__name__, highlighted.geometry().getRect()),
                              focus=type(self.app.focusWidget()).__name__,
                              target_contains_tray=target.isAncestorOf(self.window.tray_switch),
                              tray_in_view=self.window.tray_switch.mapTo(self.window.stack.currentWidget().viewport(), QPoint()).toTuple(),
                              target_in_view=target.mapTo(self.window.stack.currentWidget().viewport(), QPoint()).toTuple(),
                              scroll=self.window.stack.currentWidget().verticalScrollBar().value(),
                              viewport=self.window.stack.currentWidget().viewport().size().toTuple()))
        item, cap = next((item, cap) for item, cap in ledger._records if cap.key == 'tray')
        self.assertEqual(self.window._page, 'app')
        self.assertTrue(ledger.always_open)
        if hasattr(ledger, 'register'):
            self.assertTrue(ledger.register.hasFocus())
            self.assertFalse(item.flags() & Qt.ItemFlag.ItemIsSelectable)
        else:
            self.assertTrue(cap.controls.isAncestorOf(self.app.focusWidget()))
        self.assertIn(self.window.tray_switch, [row.control for row in cap.controls.rows])
        self.assertFalse(item.isHidden())

    def test_overview_marks_the_named_setting_above_custom_painters(self):
        from core import overview
        from PySide6.QtGui import QColor
        search = self.window.settings_filter
        for page, key in (('readiness', 'access'), ('transfers', 'clipboard'),
                          ('design', 'animation-styles'), ('crossing', 'crossing:ways')):
            with self.subTest(page=page):
                self.window._select_page('overview')
                entry = overview.target(search.entries(), page)
                search.open_result(entry)
                QTest.qWait(250)
                self.settle()
                expected = (self.window.crossing_page.sections['ways'][1] if page == 'crossing'
                            else self.window._page_ledgers[page].sections[key].title)
                target = search.highlighted[0]
                self.assertIs(target, expected)
                outline = search.highlighted[1]
                image = outline.parentWidget().grab(outline.geometry()).toImage()
                colour = QColor(theme.colour('signal'))
                matches = sum(max(abs(image.pixelColor(x, y).red() - colour.red()),
                                  abs(image.pixelColor(x, y).green() - colour.green()),
                                  abs(image.pixelColor(x, y).blue() - colour.blue())) < 20
                              for y in (0, 1, image.height() - 2, image.height() - 1)
                              for x in range(image.width()))
                self.assertGreaterEqual(matches, outline.width())
                self.assertTrue(target.visibleRegion().contains(target.rect()))

    def test_navigation_and_search_preserve_settings_bytes(self):
        path = Path(self.folder.name) / 'settings.json'
        before = path.read_bytes()
        search = self.window.settings_filter
        for query in ('wake', 'clipboard', 'frame rate', 'keyboard shortcuts', 'filter settings'):
            self.window._select_page('overview')
            search.set_query(query)
            if search.matches:
                search.open_result(search.matches[0])
            self.settle()
        self.assertEqual(before, path.read_bytes())

    def test_pending_result_does_not_take_focus_after_navigation_or_a_new_query(self):
        search = self.window.settings_filter
        self.window._select_page('overview')
        search.set_query('Language')
        search.open_result(search.matches[0])
        self.window._select_page('features')
        self.settle()
        self.assertEqual(self.window._page, 'features')
        self.assertFalse(self.window.language_choice.hasFocus())
        self.window._select_page('overview')
        search.set_query('Language')
        search.open_result(search.matches[0])
        self.window._select_page('overview')
        search.set_query('wake')
        search.focus()
        self.settle()
        self.assertEqual(search.query, 'wake')
        self.assertIs(self.window.stack.currentWidget(), search.results)
        self.assertTrue(search.active_field().hasFocus())

    def test_search_navigation_preserves_each_footers_layout_item(self):
        import shiboken6

        search = self.window.settings_filter
        footer = self.window.footer_note.parentWidget()
        source = footer.parentWidget().layout()
        item = source.itemAt(source.indexOf(footer))
        self.assertIs(item.widget(), footer)
        self.assertIs(source, self.window.overview_page.layout)

        search.set_query('Language')
        search.open_result(search.matches[0])
        self.settle()

        self.assertEqual(self.window._page, 'app')
        window_footer = self.window.footer_note.parentWidget()
        self.assertIs(window_footer.parentWidget(), self.window._zoom_content)
        self.assertFalse(footer.isVisibleTo(self.window))
        self.assertTrue(shiboken6.isValid(item))
        self.assertIs(source.itemAt(source.indexOf(footer)).widget(), footer)

        window_layout = window_footer.parentWidget().layout()
        window_item = window_layout.itemAt(window_layout.indexOf(window_footer))
        self.assertIs(window_item.widget(), window_footer)
        self.window._select_page('overview')
        self.settle()

        self.assertIs(footer.parentWidget().layout(), self.window.overview_page.layout)
        self.assertIs(self.window.footer_note.parentWidget(), footer)
        self.assertFalse(window_footer.isVisibleTo(self.window))
        self.assertTrue(shiboken6.isValid(window_item))
        self.assertIs(window_layout.itemAt(window_layout.indexOf(window_footer)).widget(), window_footer)

    def test_each_shortcut_opens_by_keyboard(self):
        search = self.window.settings_filter
        keys = tuple(self.window.shortcut_customiser.rows)
        for key in keys:
            row = self.window.shortcut_customiser.rows[key]
            self.window._select_page('overview')
            search.set_query(row['entry'].title)
            index = next(i for i, entry in enumerate(search.matches) if entry.key == 'shortcut:' + key)
            QTest.keyClick(search.active_field(), Qt.Key.Key_Down)
            search.list.setCurrentRow(index)
            QTest.keyClick(search.list, Qt.Key.Key_Return)
            self.settle()
            self.assertEqual(search.query, row['entry'].title)
            page, section = search.shortcut_home(key)
            recorder = self.window.reveal_settings_destination(page, section, {'shortcut': key})
            self.assertTrue(recorder.isVisible(), key)
        print(f'Qt: {len(keys)} shortcut destinations opened by Return')

    def test_frame_rate_is_reached_in_design(self):
        search = self.window.settings_filter
        self.window._select_page('overview')
        search.set_query('frame rate')
        entry = next(entry for entry in search.matches if entry.page == 'design' and entry.key == 'frame-rate')
        search.list.setCurrentRow(search.matches.index(entry))
        QTest.keyClick(search.list, Qt.Key.Key_Return)
        self.settle()
        ledger = self.window._page_ledgers['design']
        item, cap = next((item, cap) for item, cap in ledger._records if cap.key == 'frame-rate')
        self.assertEqual(self.window._page, 'design')
        self.assertFalse(item.isHidden())
        if hasattr(ledger, 'register'):
            self.assertEqual(item.data(0, Qt.ItemDataRole.UserRole).key, 'frame-rate')
            self.assertTrue(ledger.register.itemWidget(item, 0).isVisible())
            control = ledger._inline_controls[item][0].control
        else:
            control = cap.controls
        self.assertFalse(control.visibleRegion().isEmpty())
        focus = self.app.focusWidget()
        self.assertTrue(focus is control or control.isAncestorOf(focus), repr(focus))

    def test_every_section_label_is_indexed_and_section_opens(self):
        from core.settings_catalogue import search_settings
        from feature_ledger import is_available
        from PySide6.QtWidgets import QLabel
        search = self.window.settings_filter
        entries = search.entries()
        records = [(page, item, cap) for page, ledger in self.window._page_ledgers.items()
                   if page != 'crossing' for item, cap in ledger._records
                   if not item.isHidden() or is_available(cap.controls)]
        label_count = 0
        for page, item, cap in records:
            entries = search.entries()
            for child in cap.controls.findChildren(QLabel):
                text = child.text()
                # A block the build switches off, such as the phone preview, is left out of search.
                owner = child
                while owner is not cap.controls and owner.property('ledger_available') is not False:
                    owner = owner.parentWidget()
                if owner.property('ledger_available') is False:
                    continue
                if any(character.isalnum() for character in text):
                    self.assertTrue(search_settings(entries, text), (page, cap.key, text))
                    label_count += 1
            self.window._select_page('overview')
            search.set_query(cap.title)
            index = next(i for i, entry in enumerate(search.matches) if entry.page == page and entry.key == cap.key)
            search.list.setCurrentRow(index)
            QTest.keyClick(search.list, Qt.Key.Key_Return)
            self.settle()
            ledger = self.window._page_ledgers[page]
            self.assertFalse(item.isHidden(), (page, cap.key))
            self.assertEqual(self.window._page, page)
            if not hasattr(ledger, 'register'):
                self.assertIs(cap.controls, item)
                self.assertFalse(item.visibleRegion().isEmpty(), (page, cap.key))
            elif ledger.always_open:
                self.assertFalse(item.flags() & Qt.ItemFlag.ItemIsSelectable)
                header = ledger.register.itemWidget(item, 0)
                control = getattr(header, 'control', None) or cap.controls
                self.assertFalse(control.visibleRegion().isEmpty(), (page, cap.key))
            else:
                self.assertEqual(ledger.register.currentItem(), item)
        print(f'Qt: {len(records)} sections opened with Return; {label_count} native labels searchable')
