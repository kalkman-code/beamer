import os
import socket
import unittest
import sys
import time
from pathlib import Path
from unittest import mock
try:
    from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPalette
    from PySide6.QtWidgets import QApplication, QPushButton, QScrollArea, QVBoxLayout, QWidget
    from PySide6.QtTest import QTest
except ImportError:
    QPoint = QPointF = Qt = QTest = QApplication = QPushButton = QScrollArea = QVBoxLayout = QWidget = None
    QColor = QImage = QPainter = QPen = QPalette = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.append(str(Path(__file__).resolve().parents[2]))

import app_config
import platform_parts
from core import effects
from core import ways
import pages_win
try:
    import diagram
except ImportError:
    diagram = None

try:
    import widgets
except ImportError:  # PySide6 is only in the Windows venv
    if os.environ.get("BEAMER_REQUIRE_QT_TESTS"):
        raise
    widgets = None

try:
    import feature_ledger
except ImportError:
    if os.environ.get("BEAMER_REQUIRE_QT_TESTS"):
        raise
    feature_ledger = None


def _contact(row):
    return next((chip for chip in row.edge_chips.chips.values() if chip.kind == "contact" and not chip.isHidden()), None)


def _picked(row):
    chip = _contact(row)
    return [third for third, segment in chip.segments.items() if segment.isChecked()] if chip else []


def _corners(row):
    return [corner for corner, button in row.corner_grid.buttons.items() if button.isChecked()]


@unittest.skipIf(QApplication is None, 'needs PySide6')
class AudioAllAppsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def page(self, raw=None):
        import copy
        from audio_page import AudioPage
        from core.tests.audio_page_fixture import AudioFixture
        self.service = AudioFixture()
        self.settings = self.service.settings
        self.settings['audio_follow'].update(raw or {})
        self.saved = []
        self.service.devices['sources'] = [dict(id='windows:player', name='Synthetic player')]
        def save(value):
            self.saved.append(copy.deepcopy(value))
            self.settings['audio_follow'] = copy.deepcopy(value)
        page = AudioPage(lambda: copy.deepcopy(self.settings), save, 'windows', service=self.service)
        page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        page.resize(640, 1100)
        page.show()
        page.open_more()
        self.application.processEvents()
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        return page

    def test_new_pairing_defaults_to_all_without_authorising_capture(self):
        page = self.page()
        capture_app = page._choices['capture_app']
        self.assertEqual(capture_app.itemText(0), 'All apps')
        self.assertEqual(capture_app.currentData(), 'all')
        self.assertTrue(capture_app.isEnabled())
        self.assertEqual(self.saved, [])
        self.assertEqual(self.service.calls, [])

    def test_keyboard_choice_persists_through_refresh_and_reopening_without_capture(self):
        page = self.page()
        capture_app = page._choices['capture_app']
        capture_app.setFocus()
        QTest.keyClick(capture_app, Qt.Key.Key_End)
        self.assertEqual(capture_app.currentData(), 'windows:player')
        self.assertEqual(self.saved[-1]['capture_app'], 'windows:player')
        page.refresh()
        self.assertEqual(capture_app.currentText(), 'Synthetic player')
        self.assertEqual(self.service.calls, [])
        from audio_page import AudioPage
        reopened = AudioPage(lambda: self.settings, lambda value: None, 'windows', service=self.service)
        self.addCleanup(reopened.deleteLater)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened._choices['capture_app'].currentData(), 'windows:player')
        QTest.keyClick(capture_app, Qt.Key.Key_Home)
        self.assertEqual(self.saved[-1]['capture_app'], 'all')
        self.assertEqual(self.service.calls, [])

    def test_saved_single_app_is_preserved_even_when_currently_unavailable(self):
        page = self.page(dict(capture_app='windows:missing', capture_consent=False))
        capture_app = page._choices['capture_app']
        self.assertEqual(capture_app.itemData(0), 'all')
        self.assertEqual(capture_app.currentData(), 'windows:missing')
        self.assertIn('unavailable', capture_app.currentText())
        self.assertEqual(self.saved, [])


class SetupCardTests(unittest.TestCase):
    def test_grants_are_in_when_there_are_none_to_give_or_every_portal_row_is_ready(self):
        self.assertTrue(pages_win.grants_in({}))
        self.assertTrue(pages_win.grants_in({"capture": "ready", "remote": "ready"}))
        self.assertFalse(pages_win.grants_in({"capture": "ready", "remote": "not_requested"}))
        self.assertFalse(pages_win.grants_in({"capture": "refused", "remote": "ready"}))
        self.assertFalse(pages_win.grants_in({"capture": "unavailable", "remote": "ready"}))


class OpeningPageTests(unittest.TestCase):
    def test_readiness_while_setup_is_open_then_the_last_page(self):
        self.assertEqual(pages_win.opening_page(None, True), "readiness")
        self.assertEqual(pages_win.opening_page("design", True), "readiness")
        self.assertEqual(pages_win.opening_page(None, False), "overview")
        self.assertEqual(pages_win.opening_page("design", False), "design")
        self.assertEqual(pages_win.opening_page("nonsense", False), "overview")


class PagesWinTest(unittest.TestCase):
    def test_hide_addresses_removes_a_hostname_and_ip_without_dns(self):
        hostname = "fixture-host.example.test"
        address = "192.0.2.42"
        with mock.patch.object(socket, "gethostname", return_value=hostname):
            shown = pages_win.redact(f"{hostname} at {address}", True)
        self.assertNotIn(hostname, shown)
        self.assertNotIn(address, shown)

    @unittest.skipIf(widgets is None, "PySide6 is unavailable")
    def test_minimum_sidebar_labels_keep_a_rendered_gutter_after_each_icon(self):
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        for title, key in (("Overview", "overview"), ("Transfers", "transfers"),
                           ("Design", "design"), ("Keyboard & mouse", "features")):
            with self.subTest(title=title):
                button = widgets.PageButton(title)
                button._page_key = key
                button._compact = True
                button.setChecked(True)
                button.resize(144, 40)
                button.show()
                background = widgets.PageButton("")
                background._compact = True
                background.setChecked(True)
                background.resize(144, 40)
                background.show()
                app.processEvents()
                image = button.grab().toImage()
                background_image = background.grab().toImage()
                differs = lambda x, y: image.pixelColor(x, y).rgb() != background_image.pixelColor(x, y).rgb()
                icon_right = max(x for x in range(24) if any(differs(x, y) for y in range(image.height())))
                text_columns = [x for x in range(24, image.width())
                                if any(differs(x, y) for y in range(image.height()))]
                self.assertTrue(text_columns, "the page label must render beside its icon")
                text_left = min(text_columns)
                self.assertGreaterEqual(text_left - icon_right - 1, 5,
                                        f"rendered compact icon and label must leave a visible gutter: "
                                        f"{title}, icon through {icon_right}, text from {text_left}")
                button.close()
                background.close()

    @unittest.skipIf(widgets is None, "needs PySide6")
    def test_details_translate_the_template_once_before_formatting(self):
        import feature_details

        with mock.patch.object(feature_details, "tr",
                                side_effect=lambda text: "Translated {direction}" if text ==
                                "{direction} desktop shortcut" else "Next") as translate:
            view, _ = feature_details.details(feature_details.tr("{direction} desktop shortcut").format(
                direction=feature_details.tr("Next")))
        self.addCleanup(view.deleteLater)
        self.assertEqual(translate.call_args_list, [mock.call("{direction} desktop shortcut"), mock.call("Next")])
        self.assertEqual(view.grouped_row.title.text(), "Translated Next")
        self.assertEqual(view.toggle.text(), "")
        self.assertEqual(view.toggle.accessibleName(), "Translated Next")

    @unittest.skipIf(widgets is None, "needs PySide6")
    def test_details_reconcile_after_widget_destruction_is_harmless(self):
        import shiboken6
        from feature_details import details

        for target in ("view", "content", "toggle"):
            with self.subTest(target=target):
                view, _ = details("Options")
                shiboken6.delete(view if target == "view" else getattr(view, target))
                try:
                    view.reconcile()
                    self.app.processEvents()
                finally:
                    if shiboken6.isValid(view):
                        shiboken6.delete(view)

    @unittest.skipIf(widgets is None, "needs PySide6")
    def test_sanity7_maximum_transfer_label_remains_visible(self):
        from types import SimpleNamespace
        from PySide6.QtWidgets import QLabel
        from files_view import FilesPage
        page = FilesPage(SimpleNamespace(), app_config.default_config(), lambda *_: True, "")
        self.addCleanup(page.deleteLater)
        page.resize(640, 1800)
        page.show()
        self.app.processEvents()
        label = next(label for label in page.findChildren(QLabel) if label.text() == "Incoming size limit")
        self.assertGreaterEqual(label.width(), label.fontMetrics().horizontalAdvance(label.text()))

    def test_one_computer_hides_the_list_and_layout_controls(self):
        state = pages_win.crossing_view_state(1, "edges")
        self.assertTrue(state["one_computer"])
        self.assertFalse(state["computer_list"])
        self.assertFalse(state["layout"])
        self.assertFalse(state["pause"])

    def test_shortcut_only_keeps_the_computer_list_but_hides_edge_sections(self):
        state = pages_win.crossing_view_state(4, "shortcut")
        self.assertTrue(state["computer_list"])
        self.assertTrue(state["shortcut_only"])
        for section in ("layout", "pause", "joins", "resistance", "drag_protection"):
            with self.subTest(section=section):
                self.assertFalse(state[section])

    def test_edge_crossing_shows_layout_pause_and_edge_sections(self):
        state = pages_win.crossing_view_state(3, "edges")
        self.assertTrue(state["computer_list"])
        self.assertTrue(state["layout"])
        self.assertTrue(state["pause"])
        self.assertTrue(state["joins"])
        self.assertTrue(state["resistance"])
        self.assertTrue(state["drag_protection"])
        self.assertTrue(pages_win.crossing_view_state(5, "edges")["computer_list"])

    def test_five_computer_rows_fit_before_the_list_needs_scrolling(self):
        row_height = 44
        five = pages_win.crossing_computer_list_height(5, row_height, 4)
        self.assertEqual(five, 236)
        self.assertEqual(pages_win.crossing_computer_list_height(8, row_height, 4), five)
        self.assertEqual(pages_win.crossing_computer_list_height(0, row_height, 4), 0)

    def test_painter_snaps_a_continuous_stroke_around_a_corner(self):
        path = pages_win.perimeter_path([("top", 0.6), ("right", 0.4)])
        self.assertEqual(path, [{"side": "top", "span": [2 / 3, 1.0]},
                                {"side": "right", "span": [0.0, 1 / 3]}])
        free = pages_win.perimeter_path([("top", 0.6), ("right", 0.4)], snap=False)
        self.assertEqual(free, [{"side": "top", "span": [0.6, 1.0]},
                                {"side": "right", "span": [0.0, 0.4]}])

    def test_painter_keeps_left_edge_strokes_crossing_the_zero_boundary(self):
        expected = [{"side": "top", "span": [0.0, 0.25]},
                    {"side": "left", "span": [0.0, 0.25]}]
        self.assertEqual(pages_win.perimeter_path([("top", 0.25), ("left", 0.25)]), expected)
        self.assertEqual(pages_win.perimeter_path([("top", 0.25), ("left", 0.25)], snap=False), expected)

    def test_painted_cross_zone_leaves_the_notch_gap_and_keeps_its_job(self):
        from core import desk_zones

        document = pages_win.paint_zone(desk_zones.empty(), "this-pc", "0",
            [{"side": "top", "span": [0.1, 0.8]}], {"kind": "cross", "target": "other-pc"},
            zone_id="painted-1", notch_span=[0.4, 0.6], display_width_px=1000)
        zone = document["zones"][0]
        self.assertEqual(zone["job"], {"kind": "cross", "target": "other-pc"})
        self.assertEqual(zone["path"], [{"side": "top", "span": [0.1, 0.396]},
                                        {"side": "top", "span": [0.604, 0.8]}])

    def test_erasing_a_zone_keeps_the_separate_notch_marker(self):
        from core import desk_zones

        document = pages_win.paint_zone(desk_zones.empty(), "this-pc", "0",
            [{"side": "left", "span": [0.0, 1.0]}], {"kind": "wrap"}, zone_id="wrap-1")
        document = desk_zones.set_notch(document, "this-pc", "0", {"kind": "blocked"})
        updated = pages_win.erase_zone_path(document, "this-pc", "0",
            [{"side": "left", "span": [0.25, 0.75]}])
        self.assertEqual(updated["notches"], [{"computer": "this-pc", "display": "0",
                                               "job": {"kind": "blocked"}}])
        self.assertEqual(updated["zones"][0]["path"], [{"side": "left", "span": [0.0, 0.25]},
                                                        {"side": "left", "span": [0.75, 1.0]}])
    @classmethod
    def setUpClass(cls):
        if QApplication is not None:
            import theme
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            cls.app = QApplication.instance() or QApplication([])
            theme.init_fonts()
            cls.app.setFont(theme.font(theme.TYPE["body"]))

    def test_crossing_machine_picker_omits_peers_not_in_use(self):
        peers = [
            {"id": "A", "name": "Bee", "token": "ta", "port": 24820},
            {"id": "B", "name": "Sea", "token": "tb", "port": 24820, "in_use": False},
        ]
        self.assertEqual(pages_win.crossing_machines(peers), [("A", "Bee")])

    def test_keys_match_pages_in_order(self):
        self.assertEqual(pages_win.KEYS, tuple(page[0] for page in pages_win.PAGES))

    def test_the_sidebar_runs_in_setup_order(self):
        expected = ("overview", "crossing", "features", "design", "transfers", "audio",
                    "computers", "readiness", "app")
        if pages_win.feature_flags.APP_BEAM_ENABLED:
            expected = expected[:6] + ("app-beam",) + expected[6:]
        self.assertEqual(pages_win.KEYS, expected)
        self.assertLess(pages_win.KEYS.index("design"), pages_win.KEYS.index("transfers"))

    @unittest.skipIf(widgets is None, "PySide6 is unavailable")
    def test_every_sidebar_page_and_the_new_crossing_page_have_an_icon(self):
        self.assertTrue(set(pages_win.KEYS).issubset(widgets.PAGE_ICONS))
        self.assertIn("app-beam", widgets.PAGE_ICONS)
        self.assertIn("crossing", widgets.PAGE_ICONS)

    @unittest.skipIf(widgets is None, "PySide6 is unavailable")
    def test_sidebar_page_icons_render_distinct_vector_shapes(self):
        pictures = {}
        for key, draw in widgets.PAGE_ICONS.items():
            image = QImage(24, 24, QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor("#ffffff"), 1.55, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            draw(painter)
            painter.end()
            pictures[key] = bytes(image.constBits())
        blank = QImage(24, 24, QImage.Format.Format_ARGB32)
        blank.fill(Qt.GlobalColor.transparent)
        self.assertTrue(all(picture != bytes(blank.constBits()) for picture in pictures.values()))
        self.assertEqual(len(set(pictures.values())), len(pictures))

    @unittest.skipIf(widgets is None, "PySide6 is unavailable")
    def test_sidebar_icon_tint_tracks_selection_hover_and_both_palettes(self):
        button = widgets.PageButton("Features")
        button.resize(44, 36)
        button.setAutoExclusive(False)
        button._page_key = "features"
        dark = widgets.theme.is_dark()
        try:
            for use_dark in (True, False):
                widgets.theme.set_dark(use_dark)
                for checked, hovered, tone in ((False, False, "ink_3"),
                                               (False, True, "ink"),
                                               (True, False, "ink")):
                    button.setChecked(checked)
                    image = QImage(button.size(), QImage.Format.Format_ARGB32)
                    image.fill(Qt.GlobalColor.transparent)
                    painter = QPainter(image)
                    with mock.patch.object(button, "underMouse", return_value=hovered):
                        button._icon(painter)
                    painter.end()
                    expected = QColor(widgets.theme.colour(tone))
                    self.assertTrue(any(image.pixelColor(x, y).rgb() == expected.rgb()
                                         for x in range(image.width()) for y in range(image.height())))
        finally:
            widgets.theme.set_dark(dark)

    def test_compact_sidebar_keeps_its_full_caption_and_accessible_name(self):
        caption = "Keyboard & mouse"
        sidebar = widgets.Sidebar([("features", caption, "")], lambda _key: None)
        self.addCleanup(sidebar.deleteLater)
        sidebar.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        sidebar.show()
        button = sidebar._buttons["features"]
        for width in (640, 680, 800, 680, 640):
            sidebar.set_window_width(width)
            QApplication.processEvents()
            if width >= 680:
                rect = button._text_rect()
                layout = button._caption_layout(rect.width())
                self.assertEqual(layout.text(), caption)
                self.assertEqual(layout.lineCount(), 1)
                self.assertLessEqual(layout.lineAt(0).naturalTextWidth(), rect.width())
            else:
                self.assertTrue(button._rail)
            self.assertEqual(button.accessibleName(), caption)
            self.assertEqual(button.toolTip(), caption)

    def test_compact_sidebar_localised_captions_fit_with_marks(self):
        from core import i18n

        locales = ("it", "es", "de", "fr", "pt_BR", "zh_Hans", "ru", "tr")
        for locale in locales:
            with self.subTest(locale=locale), \
                    mock.patch.object(i18n, "_translations", i18n.load(locale)), \
                    mock.patch.object(i18n, "_language", locale):
                sidebar = widgets.Sidebar(pages_win.PAGES, lambda _key: None)
                sidebar.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                sidebar.resize(144, 700)
                sidebar.show()
                sidebar.set_window_width(680)
                QApplication.processEvents()
                self.addCleanup(sidebar.deleteLater)
                for key, button in sidebar._buttons.items():
                    caption = button.text()
                    button.setAutoExclusive(False)
                    button.setChecked(False)
                    for badge in (None, "page-app"):
                        with mock.patch.object(widgets.core_alpha, "marked", return_value=True):
                            button.set_alpha(badge)
                        for dot in (None, "amber", "fault"):
                            for selected in (False, True):
                                button.setChecked(selected)
                                button.set_dot(dot)
                                QApplication.processEvents()
                                rect = button._text_rect()
                                layout = button._caption_layout(rect.width())
                                state = (locale, key, badge, dot, selected, button.width(),
                                         rect.width(), layout.lineCount(),
                                         layout.lineAt(0).naturalTextWidth())
                                self.assertEqual(button.isChecked(), selected, state)
                                # The full translated caption can wrap in the retained sidebar (2aaf69906).
                                self.assertEqual(button.minimumHeight(), button.heightForWidth(button.width()), state)
                                self.assertEqual(layout.text(), caption, state)
                                self.assertGreater(layout.lineCount(), 0, state)
                                self.assertLessEqual(layout.boundingRect().height(), rect.height(), state)
                                for index in range(layout.lineCount()):
                                    self.assertLessEqual(layout.lineAt(index).naturalTextWidth(), rect.width(), state)
                                self.assertEqual(button.accessibleName(), caption, state)
                                self.assertEqual(button.toolTip(), caption, state)
                                mark = button.alpha_rect()
                                if mark is not None:
                                    self.assertEqual(layout.lineCount(), 1, state)
                                    caption_end = rect.x() + layout.lineAt(0).naturalTextWidth()
                                    self.assertLessEqual(caption_end + 6, mark.x(), state)

    def test_legacy_destinations_resolve_to_their_new_page(self):
        self.assertEqual({key: pages_win.page_for_destination(key) for key in (
            "overview", "crossing", "beam", "keyboard", "mobile", "design", "files", "connection",
        )}, {
            "overview": "overview", "crossing": "crossing", "beam": "features",
            "keyboard": "features", "mobile": "overview", "design": "design",
            "files": "transfers", "connection": "computers",
        })

    def test_design_picker_is_inline_and_no_dialog_route_remains(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "kvm_bridge_win.py"), encoding="utf-8") as source:
            implementation = source.read()
        self.assertNotIn("QDialog", implementation)
        self.assertNotIn("_open_effect_chooser", implementation)
        self.assertIn('self._select_page("design")', implementation)

    def test_the_footer_drops_apply_as_you_go_on_connection(self):
        self.assertEqual(pages_win.footer("design"),
                         "Changes apply as you make them. Closing this window keeps Beamer running in the tray.")
        self.assertEqual(pages_win.footer("readiness"), "Closing this window keeps Beamer running in the tray.")
        self.assertEqual(pages_win.footer("mobile"),
                         "Closing this window keeps Beamer running in the tray.")

    def test_the_footer_promises_the_tray_only_where_the_tray_is_shown_and_otherwise_says_closing_quits(self):
        self.assertEqual(pages_win.footer("design", tray=False),
                         "Changes apply as you make them. Closing this window quits Beamer.")
        self.assertEqual(pages_win.footer("readiness", tray=False), "Closing this window quits Beamer.")
        self.assertEqual(pages_win.footer("mobile", tray=False),
                         "Closing this window quits Beamer.")

    def test_the_mobile_page_promises_no_profile_editor(self):
        import importlib
        from core import feature_flags
        with mock.patch.object(feature_flags, "PHONE_FEATURES", True):
            purpose = next(purpose for key, _name, purpose in importlib.reload(pages_win).PAGES if key == "mobile")
        importlib.reload(pages_win)
        for word in ("Drawer", "Trackpad", "Pointer", "Apply", "profile"):
            self.assertNotIn(word, purpose)
        self.assertEqual(pages_win.footer("mobile"), pages_win.FOOTER_TRAY)

    def test_every_page_has_a_name_and_pages_with_subtitles_have_a_purpose(self):
        for key, name, purpose in pages_win.PAGES:
            self.assertTrue(name)
            self.assertEqual(bool(purpose), key != 'audio')
            self.assertEqual(key, key.lower())

    def test_purpose_elision_drops_only_a_partial_trailing_word(self):
        self.assertEqual(pages_win.complete_word_elision("keys and buttons that stay here, and how fast",
                                                        "keys and buttons that stay here, anc…"),
                         "keys and buttons that stay here,…")
        self.assertEqual(pages_win.complete_word_elision("keys and buttons that stay here, and how fast",
                                                        "keys and buttons that stay here,…"),
                         "keys and buttons that stay here,…")
        self.assertEqual(pages_win.complete_word_elision("keys and buttons", "keys and buttons"),
                         "keys and buttons")

    def test_no_dots_when_all_clear(self):
        self.assertEqual(pages_win.dots(False, None), {})

    def test_no_dot_for_the_healthy_firewall_tone(self):
        # "note" is Firewall's own healthy end-state -- its button just offers a manual
        # re-check, so it must not earn a dot the way an amber or fault tone does.
        self.assertEqual(pages_win.dots(False, "note"), {})

    def test_config_error_marks_connection(self):
        self.assertEqual(pages_win.dots(True, None), {"readiness": "fault"})

    def test_firewall_amber_marks_connection(self):
        self.assertEqual(pages_win.dots(False, "note-amber"), {"readiness": "amber"})

    def test_firewall_fault_marks_connection(self):
        self.assertEqual(pages_win.dots(False, "note-fault"), {"readiness": "fault"})

    def test_config_error_outranks_firewall_amber(self):
        self.assertEqual(pages_win.dots(True, "note-amber"), {"readiness": "fault"})


@unittest.skipIf(feature_ledger is None, "PySide6 is unavailable")
class CapabilityRowTests(unittest.TestCase):
    def test_inline_register_has_no_group_headings_after_a_live_palette_change(self):
        import theme
        dark = theme.is_dark()
        self.addCleanup(theme.set_dark, dark)
        theme.set_dark(True)
        capability = feature_ledger.Capability("one", "One", QWidget(), lambda: "On", "Local", "Outcome", "file", lambda: "")
        page = feature_ledger.CapabilityLedgerPage(None, [("Group", [capability])])
        self.addCleanup(page.deleteLater)
        theme.set_dark(False)
        widgets.refresh_colours(page)
        self.assertFalse(page._group_roots)
        self.assertEqual(page.register.topLevelItemCount(), 1)
        self.assertEqual(page.register.topLevelItem(0).text(0), "One")

    def test_open_inline_controls_refresh_after_row_focus_is_cleared(self):
        controls = QWidget()
        layout = QVBoxLayout(controls)
        toggle = QPushButton("Toggle")
        toggle.setCheckable(True)
        layout.addWidget(toggle)
        capability = feature_ledger.Capability("one", "One", controls, lambda: "On" if toggle.isChecked() else "Off", "Local", "Outcome", "file", lambda: "")
        page = feature_ledger.CapabilityLedgerPage(None, [("Group", [capability])])
        self.addCleanup(page.deleteLater)
        page.select("one")
        page.register.setCurrentItem(None)
        toggle.setChecked(True)
        item = page._records[0][0]
        self.assertIn("On", item.data(0, Qt.ItemDataRole.AccessibleDescriptionRole))
        toggle.blockSignals(True)
        toggle.setChecked(False)
        page.refresh_states()
        self.assertIn("Off", item.data(0, Qt.ItemDataRole.AccessibleDescriptionRole))

    def test_sanity7_stacked_register_uses_space_for_all_rows(self):
        from test_settings_layout_acceptance import SettingsLayoutAcceptance

        capabilities = [feature_ledger.Capability(str(i), str(i), QWidget(), lambda: "On", "Local", "Outcome", "file", lambda: "") for i in range(8)]
        page = feature_ledger.CapabilityLedgerPage(None, [("Group", capabilities)])
        self.addCleanup(page.deleteLater)
        page.resize(640, 1800)
        page.show()
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()
        SettingsLayoutAcceptance.settle(self)
        self.assertGreater(page._register_height, 220)
        self.assertEqual(page._register_shown_height(), page._register_height)

    def test_type_ahead_searches_outcomes_incrementally_and_resets_after_the_interval(self):
        first = feature_ledger.Capability("fixture-sending", "Send", QWidget(), lambda: "On",
            "This PC", "Share files", "file", lambda: "")
        second = feature_ledger.Capability("fixture-receiving", "Receive", QWidget(), lambda: "On",
            "This PC", "Accept offers", "file", lambda: "")
        page = feature_ledger.CapabilityLedgerPage(None, [("Files", [first, second])])
        self.addCleanup(page.close)
        register = page.register
        with mock.patch("feature_ledger.time.monotonic", side_effect=[100, 100.01, 10000]):
            register.keyboardSearch("o")
            self.assertIs(register.currentItem(), page._records[1][0])
            register.keyboardSearch("f")
            self.assertIs(register.currentItem(), page._records[1][0])
            register.keyboardSearch("s")
            self.assertIs(register.currentItem(), page._records[0][0])

    def test_compound_states_are_not_fully_active(self):
        delegate = feature_ledger._DisclosureDelegate
        self.assertFalse(delegate._active("Send on · receive off"))
        self.assertFalse(delegate._active("Back button on · forward button off"))
        self.assertTrue(delegate._active("1 of 1 phone connected · context shared with 0"))

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_rows_show_a_title_and_state_and_keep_the_shared_description_accessible(self):
        state = ["On"]
        capability = feature_ledger.Capability(
            "drag-protection", "Drag protection", QWidget(), lambda: state[0],
            "This PC only", "Stops a held-button drag from crossing this PC's configured ways.",
            "gesture", lambda: "Drag protection · " + state[0])
        page = feature_ledger.CapabilityLedgerPage(None, [("Move", [capability])])
        page.resize(420, 180)
        page.show()
        self.app.processEvents()
        image = page.grab()
        item = page._records[0][0]
        self.assertFalse(image.isNull())
        self.assertEqual(item.text(0), "Drag protection")
        page.register.setCurrentItem(None)
        page.register.keyboardSearch(capability.description)
        self.assertIs(page.register.currentItem(), item)
        self.assertIn("Drag protection", item.data(0, Qt.ItemDataRole.AccessibleTextRole))
        self.assertIn(capability.description, item.data(0, Qt.ItemDataRole.AccessibleDescriptionRole))
        self.assertNotIn("Collapsed", item.data(0, Qt.ItemDataRole.AccessibleTextRole))
        self.assertEqual(item.childCount(), 0)
        page.select(capability.key)
        self.assertFalse(page._sheet_open)
        self.assertFalse(item.isExpanded())
        self.assertIn("On", item.data(0, Qt.ItemDataRole.AccessibleDescriptionRole))
        state[0] = "Off"
        page.refresh_states()
        self.assertNotIn("Expanded", item.data(0, Qt.ItemDataRole.AccessibleTextRole))
        self.assertIn("Off", item.data(0, Qt.ItemDataRole.AccessibleDescriptionRole))
        page.close()

    def test_activity_does_not_mistake_negative_or_secondary_zero_counts(self):
        self.assertFalse(feature_ledger._DisclosureDelegate._active("Not paired"))
        self.assertFalse(feature_ledger._DisclosureDelegate._active("0 actions"))
        self.assertTrue(feature_ledger._DisclosureDelegate._active(
            "1 of 1 phone connected · context shared with 0"))


@unittest.skipIf(widgets is None, "PySide6 is unavailable")
class RevealTests(unittest.TestCase):
    """A sheet mounted at the foot of a tall page opened about 1,500 px below its button."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_reveal_scrolls_the_page_to_a_widget_mounted_far_below(self):
        area = QScrollArea()
        area.resize(300, 200)
        content = QWidget()
        layout = QVBoxLayout(content)
        filler = QWidget()
        filler.setFixedHeight(1500)
        sheet = QWidget()
        sheet.setFixedHeight(180)
        layout.addWidget(filler)
        layout.addWidget(sheet)
        area.setWidget(content)
        area.show()
        self.addCleanup(area.deleteLater)
        self.assertEqual(area.verticalScrollBar().value(), 0)
        widgets.reveal(sheet)
        top = sheet.mapTo(area.viewport(), QPoint(0, 0)).y()
        self.assertTrue(0 <= top < area.viewport().height(), f"the sheet starts at {top}, outside the view")

    def test_reveal_brings_the_whole_sheet_into_view_when_it_has_only_just_been_shown(self):
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.resize(300, 400)
        content = QWidget()
        layout = QVBoxLayout(content)
        filler = QWidget()
        filler.setFixedHeight(1500)
        sheet = QWidget()
        inner = QVBoxLayout(sheet)
        for _ in range(3):
            row = QWidget()
            row.setFixedHeight(60)
            inner.addWidget(row)
        sheet.hide()
        layout.addWidget(filler)
        layout.addWidget(sheet)
        area.setWidget(content)
        area.show()
        self.app.processEvents()
        self.addCleanup(area.deleteLater)
        sheet.setVisible(True)
        widgets.reveal(sheet)
        self.app.processEvents()
        top = sheet.mapTo(area.viewport(), QPoint(0, 0)).y()
        bottom = top + sheet.height()
        self.assertTrue(top >= 0 and bottom <= area.viewport().height(),
                        f"the sheet spans {top}..{bottom} in a {area.viewport().height()} px view")


@unittest.skipIf(widgets is None or diagram is None, "PySide6 is unavailable")
class SliderWheelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        widgets.keyboard_navigation()

    def _scroll_area(self, slider):
        area = QScrollArea()
        area.resize(240, 120)
        content = QWidget()
        content.setMinimumSize(200, 800)
        layout = QVBoxLayout(content)
        layout.addWidget(slider)
        filler = QWidget()
        filler.setFixedHeight(600)
        layout.addWidget(filler)
        area.setWidget(content)
        slider.show()
        area.show()
        self.app.processEvents()
        if platform_parts.WAYLAND:
            # Wayland activates a new window after a compositor round trip; late activation would
            # otherwise hand focus to the slider after a test clears it. Earlier tests' deferred
            # deletes would otherwise run inside the wait and outlast it.
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QTest.qWaitForWindowActive(area)
        self.assertGreater(area.verticalScrollBar().maximum(), 0)
        return area

    def _wheel(self, slider, y_delta=-120, trackpad=False):
        window = slider.window()
        point = slider.mapTo(window, slider.rect().center())
        self.assertIs(window.childAt(point), slider)
        # QTest.wheelEvent hands its position on as native pixels. On the PC's 150% desktop the
        # Ruler's centre (101, 70) arrived at (65.3, 45.7), above the 16 px Ruler (RIGSUITE).
        native = QPointF(point) * window.devicePixelRatio()
        if trackpad:
            QTest.wheelEvent(window.windowHandle(), native, QPoint(), QPoint(),
                             phase=Qt.ScrollPhase.ScrollBegin)
            QTest.wheelEvent(window.windowHandle(), native, QPoint(0, y_delta), QPoint(0, -30),
                             phase=Qt.ScrollPhase.ScrollUpdate)
            QTest.wheelEvent(window.windowHandle(), native, QPoint(), QPoint(),
                             phase=Qt.ScrollPhase.ScrollEnd)
        else:
            QTest.wheelEvent(window.windowHandle(), native, QPoint(0, y_delta))
        self.app.processEvents()

    def test_plain_widget_forwards_native_wheel_to_page(self):
        control = QWidget()
        control.setFixedSize(120, 40)
        area = self._scroll_area(control)
        self._wheel(control)
        self.assertGreater(area.verticalScrollBar().value(), 0)
        area.close()

    def test_unfocused_ruler_leaves_wheel_input_for_page_scrolling(self):
        slider = widgets.Ruler("Size", 100, step=1)
        area = self._scroll_area(slider)
        slider.clearFocus()
        slider.setValue(50)
        before = area.verticalScrollBar().value()

        self._wheel(slider)

        self.assertGreater(area.verticalScrollBar().value(), before)
        self.assertEqual(slider.value(), 50)
        self.assertFalse(slider.hasFocus())
        area.close()

    def test_unfocused_resistance_slider_leaves_wheel_input_for_page_scrolling(self):
        slider = diagram.PushStrip()
        area = self._scroll_area(slider)
        slider.clearFocus()
        slider.setValue(50)
        before = area.verticalScrollBar().value()

        self._wheel(slider)

        self.assertGreater(area.verticalScrollBar().value(), before)
        self.assertEqual(slider.value(), 50)
        self.assertFalse(slider.hasFocus())
        area.close()

    def test_focused_slider_uses_the_scroll_wheel(self):
        for slider in (widgets.Ruler("Size", 100, step=1), diagram.PushStrip()):
            with self.subTest(slider=type(slider).__name__):
                area = self._scroll_area(slider)
                slider.setFocus(Qt.FocusReason.TabFocusReason)
                self.app.processEvents()
                self.assertTrue(slider.hasFocus())
                slider.setValue(50)
                area.verticalScrollBar().setValue(1)
                self._wheel(slider, y_delta=120)
                self.assertGreater(slider.value(), 50)
                self.assertEqual(area.verticalScrollBar().value(), 1)
                area.close()

    def test_new_trackpad_gesture_over_either_slider_scrolls_page(self):
        for slider in (widgets.Ruler("Size", 100, step=1), diagram.PushStrip()):
            with self.subTest(slider=type(slider).__name__):
                area = self._scroll_area(slider)
                slider.clearFocus()
                slider.setValue(50)
                self._wheel(slider, trackpad=True)
                self.assertGreater(area.verticalScrollBar().value(), 0)
                self.assertEqual(slider.value(), 50)
                self.assertFalse(slider.hasFocus())
                area.close()

    def test_click_and_arrow_keys_still_adjust_both_sliders(self):
        for slider in (widgets.Ruler("Size", 100, step=1), diagram.PushStrip()):
            with self.subTest(slider=type(slider).__name__):
                area = self._scroll_area(slider)
                slider.clearFocus()
                slider.setValue(0)
                QTest.mouseClick(slider, Qt.MouseButton.LeftButton, pos=slider.rect().center())
                self.assertTrue(slider.hasFocus())
                self.assertGreater(slider.value(), 0)
                slider.setValue(50)
                QTest.keyClick(slider, Qt.Key.Key_Right)
                self.assertEqual(slider.value(), 50 + slider.singleStep())
                area.close()


class DesignGroupsTest(unittest.TestCase):
    def test_the_preview_opens_where_the_pointer_crosses(self):
        self.assertEqual(pages_win.preview_place(["shortcut", "corner"]), "corner")
        self.assertEqual(pages_win.preview_place(["part", "corner"]), "edge")
        self.assertEqual(pages_win.preview_place(["shortcut"]), "edge")

    def test_every_place_plays_every_style_and_says_why_when_it_differs(self):
        self.assertEqual(pages_win.place_note("glow", "corner", ["corner"]), "")
        self.assertIn("not one of this computer's ways in", pages_win.place_note("beam", "edge", ["corner"]))

    def test_glow_and_beam_tiles_read_as_the_effects_do(self):
        today = pages_win.style_groups()[0][1]
        self.assertEqual([detail for _value, _name, detail in today], ["Quiet", "Medium", "Showpiece"])

    def test_styles_are_classic_then_each_direction_in_order(self):
        groups = pages_win.style_groups()
        self.assertEqual([title for title, _items in groups],
                         ["Light"] + [title for _module, title, _ids, _packs in effects.DIRECTIONS])
        self.assertEqual([style for style, _n, _d in groups[0][1]], ["glow", "beam", "aperture"])
        effect_ids = tuple(style for _title, items in groups for style, _n, _d in items if style not in ("glow", "beam"))
        self.assertEqual(effect_ids, effects.EFFECT_IDS)
        hidden_ids = {"dig_through", "blink", "painted_tunnel", "paper-tear", "whoosh",
                      "capillary", "viscous_drop", "sumi_bloom", "light_slit", "hyperdrive", "wormhole", "teleporter"}
        self.assertTrue(hidden_ids.isdisjoint(effect_ids))

    def test_every_effect_tile_names_its_intensity(self):
        for (title, items), (_module, registered_title, ids, _packs) in zip(
                pages_win.style_groups()[1:], effects.DIRECTIONS):
            with self.subTest(group=title):
                self.assertEqual(title, registered_title)
                self.assertEqual(items, tuple(
                    (value, effects.effect(value).name,
                     effects.intensity_name(effects.effect(value).intensity)) for value in ids))
                if title in ("Membrane", "Sparks", "Instrument", "Folio", "Selvedge"):
                    self.assertEqual([detail for _s, _n, detail in items], ["Quiet", "Medium", "Showpiece"])

    def test_colours_are_grouped_as_the_styles_are(self):
        groups = pages_win.colour_groups()
        palette_directions = [direction for direction in effects.DIRECTIONS if direction[3]]
        self.assertEqual([title for title, _items in groups],
                         ['Light', 'Mono'] + [title for _module, title, _ids, _packs in palette_directions] + ['Bright'])
        self.assertEqual(dict(groups)['Mono'], tuple((key, name) for key, (name, _stops) in effects.MONO_PACKS.items()))
        self.assertEqual(groups[0][1], tuple((value, name) for value, name in pages_win.TODAY_COLOURS if value != "mono"))
        self.assertEqual(groups[-1][1], tuple((key, name) for key, (name, _stops) in effects.BRIGHT_PACKS.items()))
        for title, items in groups:
            if title in ("Light", "Mono", "Membrane", "Sparks", "Instrument", "Folio", "Selvedge", "Bright"):
                self.assertEqual(len(items), 5, title)
        for (_title, items), (_module, _name, _ids, packs) in zip(groups[2:-1], palette_directions):
            self.assertEqual(items, tuple((value, effects.pack(value)[0]) for value in packs))
        self.assertEqual(set(value for _t, items in groups for value, _name in items), set(app_config.GLOW_COLOURS))
        hidden_packs = {"clay", "blink_sunday_print", "blink_halftone", "blink_felt_tip", "brushwork",
                        "plain_paper", "warm_paper", "blue_paper", "speed", "indigo_ink", "matcha",
                        "terracotta", "neon", "vaporwave", "cyber", "scanline"}
        self.assertTrue(hidden_packs.isdisjoint(value for _title, items in groups for value, _name in items))

    def test_effects_that_cannot_load_leave_only_the_classic_choices(self):
        real = effects._load

        def missing():
            raise ImportError("No module named 'fx_membrane'")

        effects._load = missing
        try:
            styles, colours = pages_win.style_groups(), pages_win.colour_groups()
        finally:
            effects._load = real
        self.assertEqual([title for title, _items in styles], ["Light"])
        self.assertEqual([title for title, _items in colours], ["Light", "Mono"])

    def test_only_the_new_effects_count_as_effects(self):
        self.assertFalse(pages_win.is_effect("glow"))
        self.assertFalse(pages_win.is_effect("beam"))
        self.assertTrue(all(pages_win.is_effect(style) for style in effects.EFFECT_IDS))


class CrossingWaysTest(unittest.TestCase):
    def test_a_shared_side_names_its_holder_and_uses_plural_when_needed(self):
        self.assertEqual(pages_win.share_sentence(["Bee"], "right", "Oak"),
                         "Bee already crosses from the right edge of this computer. The thirds you pick go to Oak; "
                         "the rest stay with Bee.")
        self.assertEqual(pages_win.share_sentence(["Bee", "Sea"], "top", "Oak"),
                         "Bee and Sea already cross from the top edge of this computer. The thirds you pick go to Oak; "
                         "the rest stay where they are.")

    def test_edge_and_part_of_the_edge_exclude_each_other(self):
        self.assertEqual(pages_win.toggle_way(["shortcut", "edge"], "part", True), ["shortcut", "part"])
        self.assertEqual(pages_win.toggle_way(["part", "corner"], "edge", True), ["edge", "corner"])
        self.assertEqual(pages_win.toggle_way(["edge"], "edge", False), [])
        self.assertEqual(pages_win.toggle_way(["corner"], "shortcut", True), ["shortcut", "corner"])

    def test_turning_on_a_way_already_on_keeps_one_copy(self):
        self.assertEqual(pages_win.toggle_way(["edge", "edge"], "edge", True), ["edge"])

    def test_any_parts_can_be_on_but_never_none(self):
        self.assertEqual(pages_win.toggle_part(["middle"], "start", True), ["start", "middle"])
        self.assertEqual(pages_win.toggle_part(["start", "end"], "start", False), ["end"])
        self.assertEqual(pages_win.toggle_part(["end"], "end", False), ["end"])

    def test_the_parts_are_named_along_the_edge(self):
        self.assertEqual([pages_win.part_names("right")[p] for p in ("start", "middle", "end")], ["Top", "Middle", "Bottom"])
        self.assertEqual([pages_win.part_names("bottom")[p] for p in ("start", "middle", "end")], ["Left", "Middle", "Right"])
        self.assertEqual(pages_win.parts_phrase("left", ["end", "start"]), "the top and bottom of the left edge")

    def test_no_parts_reads_as_the_middle_rather_than_failing(self):
        self.assertEqual(pages_win.parts_phrase("right", []), "the middle of the right edge")
        self.assertEqual(pages_win.parts_phrase("top", ["nowhere"]), "the middle of the top edge")

    def test_each_row_shows_for_the_ways_that_use_it(self):
        rows = pages_win.crossing_rows
        # Where the Mac sits shows whatever the ways: it is where this PC's edge leads.
        self.assertEqual(rows([]), {"edge"})
        self.assertEqual(rows(["shortcut"]), {"edge", "shortcut"})
        self.assertEqual(rows(["edge"]), {"edge", "dragging", "resistance"})
        self.assertEqual(rows(["part"]), {"edge", "parts", "dragging", "resistance"})
        self.assertEqual(rows(["corner"]), {"edge", "corner", "dragging", "resistance"})
        self.assertEqual(rows(["shortcut", "part", "corner"]),
                         {"shortcut", "edge", "parts", "corner", "dragging", "resistance"})

    def test_the_keyboard_page_no_longer_claims_the_switch_key(self):
        purposes = {key: purpose for key, _name, purpose in pages_win.PAGES}
        self.assertEqual(pages_win.page_for_destination("keyboard"), "features")
        self.assertIn("keyboard and mouse", purposes["features"].lower())
        self.assertNotIn("shortcut", pages_win.SCOPE["keyboard"].lower())
        # Its controls change state, so it no longer says they do not.
        self.assertNotIn("without changing", purposes["features"])

    def test_the_mac_is_placed_left_right_above_or_below(self):
        self.assertEqual(pages_win.SIDE_CHOICES,
                         (("left", "Left"), ("right", "Right"), ("top", "Above"), ("bottom", "Below")))

    def test_the_summary_names_every_way_in_one_sentence(self):
        summary = pages_win.ways_summary
        self.assertEqual(summary(["edge"], "right", [], "top_left", "Right Ctrl", "double_tap"),
                         "Input moves to the other computer when you push through the whole right edge.")
        self.assertEqual(
            summary(["shortcut", "part", "corner"], "left", ["start"], "bottom_right", "Right Ctrl", "hold"),
            "Input moves to the other computer when you push through the top of the left edge, push diagonally into "
            "the bottom-right corner or hold Right Ctrl.")
        self.assertIn("choose at least one way", summary([], "left", [], "top_left", "F13", "hold"))

    def test_with_no_side_learned_the_summary_still_names_the_shortcut_which_needs_none(self):
        summary = pages_win.ways_summary
        self.assertEqual(summary(["edge", "corner", "shortcut"], "", [], "top_left", "Right Ctrl", "double_tap", "Bee"),
                         "Input moves to Bee when you press Right Ctrl twice. Its edges and corner wait until this computer "
                         "knows which side Bee is on.")
        self.assertEqual(summary(["edge"], "", [], "top_left", "Right Ctrl", "double_tap", "Bee"),
                         "Nothing moves input to Bee until this computer knows which side it is on.")

    def test_the_key_cap_line_says_how_the_key_is_pressed(self):
        self.assertEqual(pages_win.trigger_phrase("Right Ctrl", "double_tap"), "Right Ctrl, twice")
        self.assertEqual(pages_win.trigger_phrase("Right Ctrl", "hold"), "Right Ctrl, held")


class ArrangementGeometryTest(unittest.TestCase):
    # Where each screen sits: test_pc_three_machines.DiagramGeometryTests, one machine and several.

    def test_a_turn_takes_the_short_way_and_half_turns_go_round_the_top(self):
        turn = pages_win.turn_to
        self.assertEqual(turn(0.0, "top"), 90.0)
        self.assertEqual(turn(0.0, "bottom"), -90.0)
        self.assertEqual(turn(0.0, "left"), 180.0)
        self.assertEqual(turn(180.0, "right"), 0.0)
        self.assertEqual(turn(90.0, "bottom"), 270.0)
        self.assertEqual(turn(270.0, "top"), 90.0)
        self.assertEqual(turn(45.0, "right"), 0.0)

    def test_the_lit_marks_sit_on_the_side_that_leads_to_the_mac(self):
        rect = (0.0, 0.0, 120.0, 90.0)
        self.assertEqual(pages_win.side_segment(rect, "right"), (120.0, 0.0, 120.0, 90.0))
        self.assertEqual(pages_win.side_segment(rect, "top", *pages_win.PART_SPANS["end"]), (80.0, 0.0, 120.0, 0.0))
        self.assertEqual(pages_win.corner_box(rect, "bottom_left", 10.0), (0.0, 80.0, 10.0, 10.0))

    def test_the_push_strip_fills_to_the_resistance(self):
        self.assertEqual(pages_win.push_depth(0, 300.0), 0.0)
        self.assertEqual(pages_win.push_depth(250, 300.0), 150.0)
        self.assertEqual(pages_win.push_depth(900, 300.0), 300.0)


class SwitchGroupsTest(unittest.TestCase):
    def test_the_switch_tiles_offer_exactly_the_switch_styles(self):
        values = [value for _title, items in pages_win.switch_groups() for value, _n, _d in items]
        self.assertEqual(sorted(values), sorted(effects.SWITCH_STYLES))
        self.assertEqual(len(values), len(set(values)))

    def test_shortcut_return_styles_follow_the_crossing_directions(self):
        groups = pages_win.switch_groups()
        self.assertEqual(groups[0], ("Simple", (("match", "Same as crossing", "Plays Glow"),
                                                ("locator", "Ring", "Closes onto the pointer"),
                                                ("random", "Randomise", "Chooses an animation for each arrival"))))
        self.assertEqual(groups[1], ("Light", (("aperture", "Aperture", "Showpiece"),)))
        self.assertEqual(groups[2:-1], pages_win.style_groups()[1:])
        self.assertEqual(groups[-1][0], "Shortcut return")
        self.assertEqual([value for value, _name, _detail in groups[-1][1]], ["home_fold", "key_imprint"])


@unittest.skipIf(widgets is None, "needs PySide6")
class DesignControlsTest(unittest.TestCase):
    def setUp(self):
        from PySide6.QtWidgets import QApplication, QWidget

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self.app = QApplication.instance() or QApplication([])
        self.QWidget = QWidget

    def test_favourite_star_draws_and_toggles_in_light_and_dark(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QImage
        from PySide6.QtTest import QTest

        import theme
        from effect_library import _StarButton

        previous_dark = theme.is_dark()
        self.addCleanup(theme.set_dark, previous_dark)
        star = _StarButton("Glow")
        star.show()
        self.addCleanup(star.close)
        self.assertTrue(star.isCheckable())
        self.assertEqual(star.accessibleName(), "Add Glow to favourites")
        self.assertEqual(star.toolTip(), "Add Glow to favourites")

        for dark in (False, True):
            with self.subTest(dark=dark):
                theme.set_dark(dark)
                image = QImage(star.size(), QImage.Format.Format_ARGB32)
                image.fill(Qt.GlobalColor.transparent)
                star.render(image)
                self.assertEqual(image.pixelColor(15, 15).alpha(), 0)

                QTest.mouseClick(star, Qt.MouseButton.LeftButton)
                self.assertTrue(star.isChecked())
                self.assertEqual(star.accessibleName(), "Remove Glow from favourites")
                self.assertEqual(star.toolTip(), "Remove Glow from favourites")
                image.fill(Qt.GlobalColor.transparent)
                star.render(image)
                self.assertEqual(image.pixelColor(15, 15), QColor(theme.colour("signal")))

                QTest.keyClick(star, Qt.Key.Key_Space)
                self.assertFalse(star.isChecked())
                self.assertEqual(star.accessibleName(), "Add Glow to favourites")

    def test_jump_recorder_accepts_control_letter_text_and_function_keys(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent

        for key, text, expected in ((Qt.Key.Key_B, "\u0002", "cmd+b"),
                                    (Qt.Key.Key_A, "", "cmd+a"),
                                    (0x00C9, "", "cmd+é"),
                                    (Qt.Key.Key_F2, "", "cmd+f2")):
            with self.subTest(key=key):
                recorded = []
                recorder = widgets.JumpKeyRecorder(recorded.append)
                self.addCleanup(recorder.cancel)
                recorder._toggle()
                event = QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.ControlModifier, text)
                self.assertTrue(recorder.eventFilter(recorder, event))
                self.assertEqual(recorded, [expected])
                self.assertFalse(recorder.armed)

    def test_jump_recorder_ignores_unknown_keys_outside_unicode(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent

        recorded = []
        recorder = widgets.JumpKeyRecorder(recorded.append)
        self.addCleanup(recorder.cancel)
        recorder._toggle()
        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_unknown, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(recorder.eventFilter(recorder, event))
        self.assertEqual(recorded, [])
        self.assertTrue(recorder.armed)

    def test_one_style_across_every_group(self):
        chosen = []
        groups = [(title, [(style, name, detail, self.QWidget()) for style, name, detail in items])
                  for title, items in pages_win.style_groups()]
        tiles = widgets.TileGroups(groups, "glow", on_change=chosen.append)
        tiles.groups["Sparks"]._chosen("discharge")
        self.assertEqual((tiles.value, chosen), ("discharge", ["discharge"]))
        self.assertEqual(tiles.groups["Light"].value, "discharge")
        tiles.set_value("skin")
        self.assertEqual(chosen, ["discharge"], "set_value must not report a change")
        self.assertTrue(all(group.value == "skin" for group in tiles.groups.values()))

    def test_one_colour_across_every_row(self):
        import effect_previews  # noqa: F401 -- the page's pictures import cleanly

        chosen = []
        groups = [(title, [(value, name, app_config.palette_colours(value)) for value, name in items])
                  for title, items in pages_win.colour_groups()]
        swatches = widgets.SwatchGroups(groups, "signal", on_change=chosen.append)
        swatches._swatches["ember"].click()
        self.assertEqual((swatches.value, chosen), ("ember", ["ember"]))
        self.assertFalse(swatches._swatches["signal"].isChecked())
        swatches.set_value("mono")
        self.assertEqual((swatches.value, chosen), ("mono", ["ember"]))

    def test_an_unknown_synced_colour_clears_the_preset_selection(self):
        groups = [(title, [(value, name, app_config.palette_colours(value)) for value, name in items])
                  for title, items in pages_win.colour_groups()]
        swatches = widgets.SwatchGroups(groups, "signal")
        swatches.set_value("custom:135:#ff0000,#0000ff")
        self.assertIsNone(swatches.value)
        self.assertFalse(any(swatch.isChecked() for swatch in swatches._swatches.values()))

    def test_every_tile_draws_its_style_at_the_chosen_place_and_length(self):
        import effect_previews
        from PySide6.QtGui import QImage

        for style in ("glow", "beam", "rupture", "gauge"):
            still = effect_previews.EffectStill(style, ("#ff0000", "#0000ff"))
            still.resize(180, effect_previews.STILL_HEIGHT)
            pictures = []
            for place in ("edge", "corner"):
                still.set_place(place)
                still.set_pace(1.5)
                with self.subTest(style=style, place=place):
                    image = still.grab().toImage().convertToFormat(QImage.Format.Format_RGB32)
                    pictures.append(bytes(image.constBits()))
            self.assertEqual(len(set(pictures)), 2, style)

    def test_a_switch_tile_plays_at_the_chosen_length(self):
        import effect_previews

        still = effect_previews.SwitchStill("match", "rupture", ("#ff0000",))
        still.resize(180, effect_previews.STILL_HEIGHT)
        still.set_pace(0.75)
        still.playing_since = 0.0
        still.grab()
        self.assertIsNotNone(still.playing_since)

    def test_a_switch_still_follows_the_crossing_style(self):
        import effect_previews

        still = effect_previews.SwitchStill("match", "glow", ("#ffffff",))
        still.resize(160, effect_previews.STILL_HEIGHT)
        still.grab()
        drawn = still._image
        still.set_crossing_style("rupture")
        self.assertIsNone(still._image)
        still.grab()
        self.assertIsNot(still._image, drawn)


@unittest.skipIf(widgets is None, "needs PySide6")
class TranslatedControlFitTest(unittest.TestCase):
    def setUp(self):
        from PySide6.QtWidgets import QApplication
        from core import i18n
        import theme

        self.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        self.language = os.environ.get("BEAMER_LANGUAGE")
        os.environ["BEAMER_LANGUAGE"] = "ru"
        i18n.install("ru")
        self.roots = []

    def tearDown(self):
        from PySide6.QtCore import QCoreApplication, QEvent
        from core import i18n

        for root in self.roots:
            root.close()
            root.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        if self.language is None:
            os.environ.pop("BEAMER_LANGUAGE", None)
        else:
            os.environ["BEAMER_LANGUAGE"] = self.language
        i18n.install(self.language or "en")

    def test_stable_fit_keeps_floors_and_real_content_changes_can_shrink(self):
        root = QWidget()
        self.roots.append(root)
        root.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        layout = QVBoxLayout(root)
        text = "Synthetic wrapping text remains readable as the column changes. " * 8
        note = widgets.label(text, 'note', wrap=True)
        heading = widgets.Eyebrow('Synthetic desktop heading ' * 6)
        button = widgets.ActionButton('Synthetic wrapping action ' * 6)
        layout.addWidget(heading)
        layout.addWidget(note)
        layout.addWidget(button)
        root.setFixedWidth(360)
        root.show()

        def fit():
            for _ in range(5):
                self.app.processEvents()
                widgets.fit_height_for_width(root)
                root.adjustSize()

        fit()
        changes = []
        setter = QWidget.setMinimumHeight

        def record(view, value):
            if view.minimumHeight() != value:
                changes.append((type(view).__name__, view.minimumHeight(), value))
            return setter(view, value)

        with mock.patch.object(QWidget, 'setMinimumHeight', new=record):
            widgets.fit_height_for_width(root)
            widgets.fit_height_for_width(root)
        self.assertEqual(changes, [])
        wrapped = note.minimumHeight()
        wrapped_heading = heading.minimumHeight()
        wrapped_button = button.minimumHeight()
        note.setText('Short text')
        heading.setText('Short heading')
        button.setText('Short action')
        fit()
        self.assertLess(note.minimumHeight(), wrapped)
        self.assertLess(heading.minimumHeight(), wrapped_heading)
        self.assertLess(button.minimumHeight(), wrapped_button)
        short = note.minimumHeight()
        font = note.font()
        if font.pixelSize() > 0:
            font.setPixelSize(font.pixelSize() + 6)
        else:
            font.setPointSizeF(font.pointSizeF() + 6)
        note.setFont(font)
        fit()
        self.assertGreater(note.minimumHeight(), short)
        unstyled = note.minimumHeight()
        note.setStyleSheet('padding: 6px;')
        fit()
        self.assertGreater(note.minimumHeight(), unstyled)
        note.setText(text)
        root.setFixedWidth(240)
        fit()
        narrow = note.minimumHeight()
        root.setFixedWidth(640)
        fit()
        self.assertLess(note.minimumHeight(), narrow)

    def assert_control_fits(self, root, control):
        from PySide6.QtCore import QCoreApplication, QEvent, QRect, Qt
        from PySide6.QtWidgets import QAbstractButton, QStyle, QStyleOptionButton
        import theme

        self.roots.append(root)
        root.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        root.setStyleSheet(theme.stylesheet())
        root.setFont(theme.font(theme.TYPE["body"]))
        root.setFixedWidth(360)
        root.show()
        root.ensurePolished()
        metrics = control.fontMetrics()
        text = control.text()
        full = metrics.horizontalAdvance(text)
        narrow = max(max(metrics.horizontalAdvance(word) for word in text.split()) + 6, full * 3 // 4)
        self.assertLess(narrow, full, "The fixture must require more than one line with the current font")

        def content_rect():
            if isinstance(control, QAbstractButton):
                option = QStyleOptionButton()
                control.initStyleOption(option)
                return control.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, control)
            return control.contentsRect()

        chrome = control.width() - content_rect().width()
        for room in (narrow, full + 40, narrow):
            with self.subTest(text=text, content_width=room):
                control.setFixedWidth(room + chrome)
                for _ in range(5):
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                    self.app.processEvents()
                    widgets.fit_height_for_width(root)
                    root.adjustSize()
                rect = content_rect()
                self.assertTrue(control.isVisible())
                if room < full:
                    self.assertLess(rect.width(), full)
                    wraps = control.hasHeightForWidth() if isinstance(control, QAbstractButton) else control.wordWrap()
                    self.assertTrue(wraps, f"{text!r} cannot fit on one line and must wrap")
                required = metrics.boundingRect(QRect(0, 0, rect.width(), 10000),
                                               int(Qt.TextFlag.TextWordWrap), text).height()
                self.assertGreaterEqual(rect.height(), required)
                self.assertEqual(control.text(), text)

    def test_manage_groups_wraps_without_losing_its_alpha_mark_or_toggle(self):
        from core.i18n import tr
        from machines_win import MachinesModule

        module = MachinesModule(*(lambda *_: None for _ in range(6)))
        self.assert_control_fits(module, module.groups_button)
        from core import alpha as core_alpha
        holder = module.groups_button.parentWidget()
        if core_alpha.ACTIVE:
            self.assertTrue(holder.badge.isVisible())
        else:
            self.assertIsNone(getattr(holder, "badge", None))
        module.groups_button.click()
        self.assertFalse(module.groups.isHidden())
        self.assertEqual(module.groups_button.text(), tr("Hide groups"))
        module.groups_button.click()
        self.assertTrue(module.groups.isHidden())
        self.assertEqual(module.groups_button.text(), tr("Manage groups"))

    def test_desktop_shortcuts_heading_wraps_in_its_real_module(self):
        from types import SimpleNamespace as NS
        from core import return_edge
        from core.i18n import tr
        from virtual_desktop_controls import LocalActionsModule

        backend = NS(parts=NS(WAYLAND=False, desktop=NS()), machine_zones=lambda _: [],
                     displays=lambda: {"synthetic": return_edge.Rect(0, 0, 1920, 1080)})
        app = NS(local_action_backend=backend, sender=NS(jump_recording=False, _entries=[]),
                 _save_local_actions=lambda _: None)
        actions = LocalActionsModule(app, None)
        self.roots.append(actions)
        module = actions.shortcuts_module
        heading = module.eyebrow
        self.assertEqual(heading.text(), tr("Set and check system desktop shortcuts"))
        self.assert_control_fits(module, heading)
        self.assertEqual(heading.property("vernier"), "eyebrow")

    def test_choose_destination_wraps_and_still_saves_the_selected_folder(self):
        from types import SimpleNamespace as NS
        from files_view import FilesPage

        saved = []
        page = FilesPage(NS(), app_config.default_config(), lambda *args: saved.append(args) or True, "")
        self.assert_control_fits(page, page.choose_destination)
        with mock.patch("files_view.FilesPage._choose_paths", return_value=["synthetic-destination"]):
            page.choose_destination.click()
        self.assertEqual(saved, [("files_destination", "synthetic-destination")])
        self.assertEqual(page.destination, "synthetic-destination")


@unittest.skipIf(widgets is None, "needs PySide6")
class CrossingPageTest(unittest.TestCase):
    """The Crossing page's rows and chips, set from one machine's ways in the settings, in the real
    window built offscreen, which starts no receiver, hooks or announcer."""

    def setUp(self):
        import tempfile
        from pathlib import Path

        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtWidgets import QApplication
        from actions_on_fixture import actions_on_for
        actions_on_for(self, "test_grouped_map_scrolls_with_its_section_and_routes_additional_controls",
                        "test_saved_local_zone_jobs_refresh_config_and_runtime_actions")
        if self._testMethodName in {
            "test_arrange_control_replaces_the_editing_map_and_resets_the_tool",
            "test_grouped_map_scrolls_with_its_section_and_routes_additional_controls",
            "test_crossing_zone_controls_are_attached_to_the_crossing_page",
            "test_sanity7_crossing_selections_use_the_checked_choice_style",
            "test_solo_shortcut_mode_keeps_local_zone_creation_available",
        }:
            self.enterContext(mock.patch("core.feature_flags.LEGACY_ZONE_EDITOR_ENABLED", True))

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        self.app = QApplication.instance() or QApplication([])
        import kvm_bridge_win
        import theme
        from core import protocol
        from core.tests import responder_harness as harness

        self.enterContext(mock.patch.object(theme, "watch_system"))
        self.enterContext(mock.patch.object(kvm_bridge_win, "_NATIVE_PLATFORM", "offscreen"))
        self.enterContext(mock.patch.object(kvm_bridge_win.capture_win.Hooks, "start",
                                           side_effect=AssertionError("native capture forbidden")))
        theme.init_fonts()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "settings.json"
        settings = app_config.migrate(None, machine_id=protocol.id_text(harness.HERE))
        self.peer = protocol.id_text(harness.B)
        settings["peers"] = [harness.entry(harness.B, "Mac", side="right")]
        settings["port"] = harness.free_port()
        app_config.write_settings(self.path, settings)
        self.page = kvm_bridge_win.WindowsApplication(self.path, input_controller_available=False)
        self.page._send_to = lambda peer, message: True
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.Type.DeferredDelete)
        self.addCleanup(self.page.deleteLater)
        self.addCleanup(self.page.quit)
        self.page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.page.show()
        self.app.processEvents()

    def ways(self, methods=(), parts=("middle",), side=None):
        app_config.set_ways(self.path, self.peer, side=side, methods=list(methods), parts=list(parts), corner="top_left")
        self.page.settings_watcher.fileChanged.emit(str(self.path))
        self.page._pull_peer_fields()

    def test_crossing_header_controls_exist_before_ledger_build_and_stay_in_the_header(self):
        self.assertIsNotNone(self.page.pause_button)
        self.assertIsNotNone(self.page.crossing_layout_button)
        self.assertIs(self.page.pause_button.parentWidget(), self.page.crossing_layout_button.parentWidget())

    def test_arrange_control_replaces_the_editing_map_and_resets_the_tool(self):
        from PySide6.QtWidgets import QTreeWidget
        self.page._select_page("crossing")
        self.page.crossing_page.show_extras(True)
        self.page.crossing_page.back_button.click()
        self.page.crossing_page.show_advanced_edges(True)
        self.page.crossing_tool_buttons["reset"].click()
        self.app.processEvents()
        self.assertFalse(self.page.crossing_page.showing_extras)
        self.assertFalse(self.page.crossing_page.findChildren(QTreeWidget))
        self.assertTrue(self.page.crossing_page.showing_advanced_edges)
        self.assertTrue(self.page.crossing_zone_editor.isVisible())
        self.assertFalse(self.page.atlas_canvas.isVisible())
        self.page.crossing_page.show_advanced_edges(False)
        self.app.processEvents()
        self.assertTrue(self.page.crossing_page.arranging)
        self.assertTrue(self.page.atlas_canvas.isVisible())
        self.assertFalse(self.page.crossing_zone_editor.isVisible())

    def test_grouped_map_scrolls_with_its_section_and_routes_additional_controls(self):
        from test_settings_layout_acceptance import SettingsLayoutAcceptance
        from PySide6.QtWidgets import QAbstractButton

        self.enterContext(mock.patch('motion.reduced', return_value=True))
        self.page.resize(1100, 1200)
        self.page._select_page("crossing")
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()
        self.page.show()
        SettingsLayoutAcceptance.settle(self)
        root = self.page.stack.currentWidget()
        stage = self.page.crossing_stage
        scroll = self.page.crossing_deck_scroll
        self.assertIs(root, scroll)
        self.assertIs(stage, self.page.crossing_page.map_stage)
        self.assertTrue(self.page.crossing_page.sections['map'][0].isAncestorOf(stage))
        settings_before = self.path.read_bytes()
        for width, height, compact in ((1400, 1200, False), (820, 700, False),
                                       (640, 600, None), (640, 420, True), (1400, 1200, False)):
            with self.subTest(size=(width, height), compact=compact):
                self.page.resize(width, height)
                self.page._select_feature_capability('crossing-overview')
                self.page.crossing_page.other_ways_button.setChecked(False)
                self._settle_crossing_geometry()
                self.assertTrue(scroll.column_fit.column.isAncestorOf(stage))
                self.assertTrue(stage.isAncestorOf(self.page.atlas_canvas_hint))
                self.assertIs(self.page.atlas_canvas.parentWidget(), stage)
                self.assertTrue(stage.isVisible())
                self.assertTrue(self.page.atlas_canvas.isVisible())
                self.assertGreaterEqual(self.page.atlas_canvas.height(), 150)
                self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
                self.assertGreaterEqual(scroll.viewport().height(), 100)
                self.page._select_feature_capability("desktop-actions")
                self._settle_crossing_geometry()
                self.assertTrue(self.page.local_actions_module.isVisible())
                self.assertTrue(self.page.crossing_page.extras.isVisible())
                self.assertTrue(self.page.crossing_page.back_button.isVisible())
                self.assertEqual(self.page.crossing_page.back_button.text(), "Back to Crossing")
                bar = scroll.verticalScrollBar()
                self.assertGreater(bar.maximum(), bar.minimum())
                bar.setValue(bar.minimum())
                self._settle_crossing_geometry()
                actions = self.page.local_actions_module
                before_scroll = actions.mapTo(root, QPoint()).y()
                previous_scroll = bar.value()
                bar.setValue(bar.maximum())
                self._settle_crossing_geometry()
                self.assertGreater(bar.value(), previous_scroll)
                self.assertEqual(actions.mapTo(root, QPoint()).y(), before_scroll - (bar.value() - previous_scroll))
                details_toggle, = (control for control in actions.findChildren(QAbstractButton)
                                   if control.accessibleName() == "Where or how this action starts")
                for control in (self.page.crossing_page.back_button, actions.selection,
                                actions.display, actions.action, actions.enabled, details_toggle,
                                actions.apply, actions.clear):
                    self.assertTrue(control.isVisibleTo(self.page))
                    scroll.ensureWidgetVisible(control, 0, 0)
                    self._settle_crossing_geometry()
                    rectangle = control.rect().translated(control.mapTo(scroll.viewport(), QPoint()))
                    self.assertTrue(scroll.viewport().rect().contains(rectangle), control.accessibleName())
                self.page._select_feature_capability("crossing-overview")
                self._settle_crossing_geometry()
                self.assertTrue(self.page.atlas_canvas_hint.isVisible())
                self.assertTrue(self.page.crossing_page.main.isVisible())
                self.assertEqual(self.page.crossing_extra_button.text(), "More")
                bar.setValue(bar.minimum())
                self._settle_crossing_geometry()
                before_scroll = stage.mapTo(root, QPoint()).y()
                bar.setValue(bar.maximum())
                self._settle_crossing_geometry()
                self.assertEqual(stage.mapTo(root, QPoint()).y(), before_scroll - bar.value())
                for control in (self.page.atlas_canvas, self.page.atlas_canvas_hint):
                    scroll.ensureWidgetVisible(control, 0, 0)
                    self._settle_crossing_geometry()
                    rectangle = control.rect().translated(control.mapTo(scroll.viewport(), QPoint()))
                    self.assertTrue(scroll.viewport().rect().contains(rectangle))
                self.page.crossing_page.advanced_edges_button.click()
                self._settle_crossing_geometry()
                self.assertTrue(self.page.crossing_zone_editor.isVisible())
                self.assertFalse(self.page.crossing_ledger.isVisible())
                self.page.crossing_page.other_ways_button.click()
                self._settle_crossing_geometry()
                self.assertTrue(self.page.crossing_ledger.isVisible())
                self.page.crossing_page.advanced_back_button.click()
                self._settle_crossing_geometry()
        self.assertEqual(self.path.read_bytes(), settings_before)

    def _settle_crossing_geometry(self):
        for _ in range(8):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def test_sanity7_crossing_selections_use_the_checked_choice_style(self):
        import theme
        self.addCleanup(self.page._apply_appearance, "dark" if theme.is_dark() else "light")
        self.page._select_page("crossing")
        self.page.crossing_page.show_advanced_edges(True)
        before = self.path.read_bytes()
        for dark in (True, False):
            self.page._apply_appearance("dark" if dark else "light")
            self._settle_crossing_geometry()
            buttons = list(self.page.crossing_mode_buttons.values()) + list(self.page.crossing_tool_buttons.values())
            selected = [button for button in buttons if button.isVisibleTo(self.page) and button.isChecked()]
            self.assertTrue(selected, "The visible Crossing controls must include a selected choice")
            for button in selected:
                with self.subTest(dark=dark, choice=button.text()):
                    image = button.grab().toImage()
                    background = QColor(theme.colour("ink" if button.isEnabled() else "well")).rgb()
                    foreground = QColor(theme.colour("ground" if button.isEnabled() else "ink_2")).rgb()
                    pixels = [image.pixelColor(x, y).rgb() for y in range(image.height()) for x in range(image.width())]
                    self.assertGreater(pixels.count(background), image.width() * image.height() // 2, button.text())
                    # FreeType may anti-alias small semibold text without one exact-colour pixel,
                    # so count text pixels within a few steps of the foreground.
                    near = QColor(foreground)
                    ink = sum(1 for value in pixels
                              if max(abs(QColor(value).red() - near.red()), abs(QColor(value).green() - near.green()),
                                     abs(QColor(value).blue() - near.blue())) <= 16)
                    self.assertGreater(ink, 5, button.text())
        self.assertEqual(self.path.read_bytes(), before)

    def test_sanity7_single_display_and_crossing_help_use_current_names(self):
        from types import SimpleNamespace
        from grouped_settings import OptionRow
        with mock.patch.object(self.page, "_own_displays", return_value={"0": SimpleNamespace(width=1920, height=1080)}):
            self.page._refresh_crossing_computer_detail()
        self.assertIn("1 display:", self.page.crossing_computer_detail.text())
        from core import profiles
        switch = self.page.same_checks["ways"]
        expected = profiles.crossing_sharing_title(self.page._window_settings(), hide=self.page._hide_addresses())
        self.assertEqual(switch.accessibleName(), expected)
        row = switch.parentWidget()
        while row is not None and not isinstance(row, OptionRow):
            row = row.parentWidget()
        self.assertIsInstance(row, OptionRow)
        self.assertIs(row.control, switch)
        self.assertIs(switch.parentWidget(), row.header)
        self.assertEqual(row.title.text(), switch.accessibleName())

    def test_sanity7_outgoing_key_route_scope_matches_the_action(self):
        capability = next(cap for ledger in self.page._capability_ledgers for _, cap in ledger._records if cap.key == "key-routes")
        self.assertIn("outgoing", capability.scope)

    def test_sanity7_design_states_use_visible_names_without_changing_saved_values(self):
        self.page.glow_colour_choice.set_value("mono_silver")
        before = self.path.read_bytes()
        ledger = self.page._page_ledgers["design"]
        states = {cap.key: cap.state() for _, cap in ledger._records}
        self.assertEqual(states["colour-palette"], "Silver")
        self.assertIn(('design', 'frame-rate'), self.page.settings_destinations)
        self.assertEqual(self.page._frame_rate_name(), 'Display rate')
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn(self.page.pause_button, self.page.pause_row.findChildren(QPushButton))

    def test_remote_permission_summary_uses_the_opposite_side_of_each_local_grant(self):
        settings = app_config.load_settings(self.path)
        for drives, driven in ((True, False), (False, True)):
            with self.subTest(drives=drives, driven=driven):
                settings["peers"][0].update(allow_drive=drives, send=driven)
                self.page._refresh_crossing_computers(settings, settings["peers"])
                description = self.page._crossing_computer_buttons[self.peer].accessibleDescription()
                self.assertIn("Drives others: " + ("On" if drives else "Off"), description)
                self.assertIn("Can be driven: " + ("On" if driven else "Off"), description)

    def test_crossing_zone_controls_are_attached_to_the_crossing_page(self):
        self.page._select_page("crossing")
        self.page.crossing_page.show_advanced_edges(True)
        self.assertIs(self.page.crossing_page.map_editor_row.content_only, self.page.crossing_zone_editor)
        self.assertTrue(self.page.crossing_page.map_editor_row.isAncestorOf(self.page.crossing_zone_editor))
        self.assertTrue(self.page.crossing_page.sections['advanced-zones'][0].isAncestorOf(self.page.crossing_zone_editor))
        self.assertTrue(self.page.crossing_page.advanced_edges.isAncestorOf(self.page.crossing_zone_editor))
        self.assertTrue(self.page.crossing_zone_editor.canvas.isVisible())
        self.assertFalse(self.page.crossing_zone_module.isVisible())
        self.assertFalse(self.page.crossing_computers.isVisible())

    def test_shared_computer_selection_updates_the_profile_and_zone_editor_target(self):
        from core import crossing_state

        settings = app_config.load_settings(self.path)
        settings["peers"][0]["ways"] = dict(edge=False, thirds=[], edges=[], corner=False, notch=False)
        settings = crossing_state.set_same_ways(settings, True, platform="pc", now=100)["settings"]
        profile = settings["crossing_desk"]["profiles"][settings["crossing_desk"]["active"]["value"]]
        self.assertNotIn(self.peer, profile.get("rows", {}))
        self.assertFalse(profile.get("zones", {}).get("value", {}).get("zones"))
        app_config.write_settings(self.path, settings)
        self.page._pull_peer_fields()
        self.page._select_crossing_computer(self.peer)
        self.assertEqual(self.page._profile_machine(), self.peer)
        context = self.page._zone_editor_context()
        self.assertEqual(context["computer"], self.peer)
        self.assertEqual(context["targets"], [settings["machine_id"]])

    def test_zone_editor_keeps_the_selected_display_when_context_refreshes(self):
        editor = self.page.crossing_zone_editor
        context = self.page._zone_editor_context()
        context["displays"] = [("one", "First", 1920, 1080, None),
                               ("two", "Second", 2560, 1440, None)]
        editor.context = lambda: context
        editor.refresh_context()
        editor.display.setCurrentIndex(1)
        editor.refresh_context()
        self.assertEqual(editor.display.currentData()[0], "two")
        self.assertEqual(editor._display, "two")

    def test_saved_local_zone_jobs_refresh_config_and_runtime_actions(self):
        from core import crossing_state, desk_zones

        settings = app_config.load_settings(self.path)
        settings = crossing_state.set_same_ways(settings, True, platform="pc", now=100)["settings"]
        app_config.write_settings(self.path, settings)
        machine = self.page._config.machine_id
        # A zone on a screen this computer does not have is dropped, and the first screen's id is
        # platform-specific ("1" on Windows, "0" under Linux offscreen).
        display = next(iter(settings.get("layout", {}).get(machine, {}).get("displays", {})), "1")
        document = {"version": desk_zones.VERSION, "zones": [
            {"id": "wrap-local", "computer": machine, "display": display,
             "path": [{"side": "left", "span": [0.0, 1.0]}], "job": {"kind": "wrap"}},
            {"id": "next-local", "computer": machine, "display": display,
             "path": [{"side": "right", "span": [0.0, 1.0]}], "job": {"kind": "next"}},
        ], "notches": []}

        self.assertTrue(self.page._save_zone_document(document))
        actions = self.page._config.virtual_desktops["actions"]
        self.assertTrue({"wrap-local", "next-local"}.issubset({row["id"] for row in actions}))
        self.assertEqual(self.page.local_actions.config["actions"], actions)

    def _open_solo_shortcut_map(self):
        from core import crossing_state, profiles
        from core.tests.responder_harness import MONITORS

        self.enterContext(mock.patch.object(self.page, "_own_displays", return_value={"1": MONITORS[0]}))
        settings = app_config.load_settings(self.path)
        settings["peers"] = []
        settings["zones"] = []
        settings = crossing_state.set_same_ways(settings, True, platform="pc", now=100)["settings"]
        settings = crossing_state.set_crossing_mode(settings, "shortcut", platform="pc", now=101)["settings"]
        app_config.write_settings(self.path, settings)
        self.page._pull_peer_fields()
        self.page._reflect_ways()
        self.page._select_page("crossing")
        self.assertEqual(profiles.runtime_mode(self.page._profile_settings()), "shortcut")
        return settings["machine_id"]

    def test_solo_shortcut_map_stays_visible_without_the_legacy_zone_editor(self):
        machine = self._open_solo_shortcut_map()
        self.assertTrue(self.page.atlas_canvas.isVisible())
        self.assertIn(machine, self.page.atlas_canvas.tiles)
        self.page.crossing_page.show_advanced_edges(True)
        self.assertTrue(self.page.crossing_page.advanced_edges.isVisible())
        self.assertIsNone(self.page.crossing_page.map_editor_row)
        self.assertFalse(self.page.crossing_zone_editor.isVisible())

    def test_solo_shortcut_mode_keeps_local_zone_creation_available(self):
        machine = self._open_solo_shortcut_map()
        self.page.crossing_page.show_advanced_edges(True)
        self.assertFalse(hasattr(self.page, "crossing_zone_more"))
        self.assertTrue(self.page.crossing_zone_module.isHidden())
        self.assertTrue(self.page.crossing_zone_editor.isVisible())
        self.assertTrue(self.page.crossing_zone_editor.canvas.isVisible())
        self.assertEqual({computer for computer, *_ in self.page.crossing_zone_editor.canvas.map_frames()},
                         {machine})
        self.assertTrue(self.page.crossing_tool_buttons["reset"].isEnabled())

    def test_zone_editor_keeps_unsnapped_edge_geometry_with_alt_held(self):
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtTest import QSignalSpy
        from core.tests.responder_harness import MONITORS

        self.enterContext(mock.patch.object(self.page, "_own_displays", return_value={"1": MONITORS[0]}))
        self.page._select_page("crossing")
        editor = self.page.crossing_zone_editor
        editor.refresh_context()
        editor._set_mode("paint")
        for modifiers in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.AltModifier):
            with self.subTest(modifiers=modifiers):
                rect = editor.canvas._screen_rect()
                start = QPointF(rect.right(), rect.top() + .17 * rect.height())
                end = QPointF(rect.right(), rect.top() + .61 * rect.height())
                finished = QSignalSpy(editor.canvas.pathFinished)
                for kind, point, button, buttons in (
                    (QEvent.Type.MouseButtonPress, start, Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton),
                    (QEvent.Type.MouseMove, end, Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton),
                    (QEvent.Type.MouseButtonRelease, end, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton),
                ):
                    event = QMouseEvent(kind, point, point, button, buttons, modifiers)
                    QCoreApplication.sendEvent(editor.canvas, event)
                self.assertEqual(finished.count(), 1)
                path = finished.at(0)[0]
                self.assertEqual(len(path), 1)
                self.assertEqual(path[0]["side"], "right")
                self.assertAlmostEqual(path[0]["span"][0], .17)
                self.assertAlmostEqual(path[0]["span"][1], .61)

    def test_design_frame_rate_offers_and_saves_all_three_choices(self):
        import frame_clock
        self.addCleanup(frame_clock.set_divisor, 1)
        choice = self.page.frame_rate_choice.view
        self.assertEqual([(choice.itemData(index), choice.itemText(index)) for index in range(choice.count())],
                         [("display", 'Display rate'), ("half", "Half rate"), ("quarter", "Quarter rate")])
        choice.setCurrentIndex(choice.findData("quarter"))
        choice.activated.emit(choice.currentIndex())
        self.assertEqual(app_config.load_config(self.path).frame_rate, "quarter")

    def test_offline_pairing_is_not_ready_and_inspection_preserves_disabled_ways(self):
        ledger = self.page.crossing_page
        self.assertEqual(self.page._peer_caps(), {})
        for methods in (("edge",), ()):
            with self.subTest(methods=methods):
                self.ways(methods=methods)
                saved = self.path.read_bytes()
                ledger.select("crossing-overview")
                ledger.refresh_states()
                self.assertEqual(ledger._active_capability.state(), "Paired")
                ledger.select("crossing-ways")
                ledger.refresh_states()
                self.assertEqual(ledger._active_capability.state(), "On" if methods else "Off")
                self.assertEqual(self.path.read_bytes(), saved)
    def test_mouse_only_switch_saves_applies_when_supported_and_reflects_without_resaving(self):
        from unittest import mock

    def test_mouse_only_choice_saves_applies_and_reflects_without_resaving(self):
        from unittest import mock
        import platform_parts

        if platform_parts.WAYLAND:
            self.assertFalse(self.page.input_mode_choice._buttons["mouse"].isEnabled())
            self.assertFalse(self.page.input_mode_choice._buttons["keyboard"].isEnabled())
            self.assertEqual(self.page.input_mode_choice._buttons["mouse"].accessibleName(),
                             "Mouse only, unavailable on Wayland")
            self.page.input_mode_choice._buttons["keyboard"].click()
            self.assertEqual(app_config.load_config(self.path).input_mode, "both")
            self.assertEqual(self.page.sender.input_mode, "both")
            self.assertFalse(self.page.sender._ignore_gate.mouse_only)
            return

        self.assertEqual(self.page._config.input_mode, "both")
        self.page.input_mode_choice._buttons["mouse"].click()
        self.assertTrue(app_config.load_config(self.path).mouse_only)
        wayland = sys.platform.startswith("linux") and platform_parts.session(os.environ) == "wayland"
        self.assertEqual(self.page.sender._ignore_gate.mouse_only, not wayland)
        config = app_config.load_config(self.path)
        config.mouse_only = False
        config.input_mode = "both"
        with mock.patch.object(self.page, "_persist") as persist:
            self.page._reflect_config(config)
            self.assertTrue(self.page.input_mode_choice._buttons["both"].isChecked())
            persist.assert_not_called()

    def test_mouse_only_choice_restores_state_if_saving_fails(self):
        from unittest import mock
        import platform_parts

        if platform_parts.WAYLAND:
            self.assertFalse(self.page.input_mode_choice._buttons["mouse"].isEnabled())
            return

        with mock.patch.object(self.page, "_persist", return_value=False):
            self.page.input_mode_choice._buttons["mouse"].click()
        self.assertFalse(self.page._config.mouse_only)
        self.assertEqual(self.page._config.input_mode, "both")
        self.assertTrue(self.page.input_mode_choice._buttons["both"].isChecked())
        self.assertFalse(self.page.sender._ignore_gate.mouse_only)

    def test_synced_media_policy_and_home_chord_refresh_the_shortcut_controls(self):
        from unittest import mock

        config = app_config.load_config(self.path)
        self.assertFalse(self.page.media_receive.isChecked())
        config.media_policy = "receive"
        config.home_chord = "cmd+shift+f11"
        with mock.patch.object(self.page, "_persist") as persist:
            self.page._reflect_config(config)
        self.assertTrue(self.page.media_receive.isChecked())
        self.assertIn("Only with the keyboard", self.page.media_receive_note.text())
        self.assertEqual(self.page.home_chord_recorder.value, "cmd+shift+f11")
        persist.assert_not_called()

    def test_fixture_releases_window_before_the_next_case(self):
        from shiboken6 import isValid

        page = self.page
        self.doCleanups()
        self.assertFalse(isValid(page))

    def test_incoming_layout_keeps_a_locally_held_paired_tile_when_missing(self):
        from core import protocol, settings_sync
        from core.tests import responder_harness as harness

        settings = app_config.load_settings(self.path)
        paired = protocol.id_text(bytes(range(110, 126)))
        own = settings["machine_id"]
        settings["peers"][0]["paired_with"] = [paired]
        settings["layout"][own] = {"x": 0, "y": 0, "w": 160, "h": 100}
        settings["layout"][self.peer] = {"x": 172, "y": 0, "w": 160, "h": 100}
        settings["layout"][paired] = {"x": 500, "y": 100, "w": 160, "h": 100, "name": "Test box"}
        app_config.write_settings(self.path, settings)
        self.page._config = app_config.load_config(self.path)
        source_id = protocol.read_id(self.peer)
        self.page._peer_caps = lambda: {source_id: {"settings", "layout"}}
        self.page._design_peer_caps = lambda: {self.peer: {"settings", "layout"}}
        incoming = {
            settings["machine_id"]: dict(settings["layout"][settings["machine_id"]]),
            self.peer: dict(settings["layout"][self.peer]),
        }
        data = settings_sync.message_data(False, 0, by=self.peer,
                    layout_state={"set_at": self.page._config.layout_set_at + 1, "by": self.peer, "tiles": incoming})

        self.page._on_settings(self.peer, data)

        self.assertEqual(app_config.load_settings(self.path)["layout"][paired], settings["layout"][paired])

    def test_each_gap_has_its_own_ledger_place_instruction(self):
        from core import protocol
        from core.tests import responder_harness as harness
        settings = app_config.load_settings(self.path)
        second = protocol.id_text(harness.C)
        settings["peers"].append(harness.entry(harness.C, "Other", side="right"))
        settings["layout"][second] = dict(x=500, y=100, w=160, h=100)
        app_config.write_settings(self.path, settings)
        self.page._pull_peer_fields()
        row = self.page.crossing_ledger.rows[second]
        self.assertIsNone(_contact(row))
        self.assertEqual(_corners(row), [])
        self.assertFalse(any(button.isEnabled() for button in row.corner_grid.buttons.values()))

    def test_the_native_titlebar_can_maximise_and_has_no_width_cap(self):
        from PySide6.QtCore import Qt

        self.assertTrue(self.page.windowFlags() & Qt.WindowType.WindowMaximizeButtonHint)
        self.assertEqual(self.page.maximumWidth(), 16777215)

    def test_crossing_controls_and_diagram_stay_in_a_capped_column(self):
        from PySide6.QtWidgets import QApplication

        import tokens

        self.page.resize(2560, 1440)
        self.page.show()
        self.page._select_feature_capability("crossing-overview")
        QApplication.processEvents()

        self.assertLessEqual(self.page.atlas_canvas.width(), tokens.CROSSING_CONTENT_MAX)

    def test_ledger_jump_opens_the_canonical_recorder_and_arms_its_hint(self):
        before = self.path.read_bytes()
        self.page._select_feature_capability('crossing-ways')
        self.page.crossing_page.other_ways_button.setChecked(True)
        self._settle_crossing_geometry()
        row = self.page.crossing_ledger.rows[self.peer]
        self.assertEqual(row.jump.key.text(), "Change jump shortcut ›")
        self.assertTrue(row.jump.hint.isHidden())
        self.page.crossing_deck_scroll.ensureWidgetVisible(row.jump)
        self._settle_crossing_geometry()
        QTest.mouseClick(row.jump, Qt.MouseButton.LeftButton)
        self._settle_crossing_geometry()
        shortcut_row = self.page.switching_shortcuts.rows['peer:' + self.peer]
        recorder, escape = shortcut_row['recorder'], shortcut_row['escape']
        self.assertFalse(row.jump.armed)
        self.assertTrue(row.jump.hint.isHidden())
        self.assertFalse(self.page.sender.jump_recording)
        self.assertTrue(recorder.isVisibleTo(self.page))
        for _ in range(500):
            if not recorder.visibleRegion().isEmpty():
                break
            QTest.qWait(20)
        self.assertFalse(recorder.visibleRegion().isEmpty())
        self.assertTrue(escape.isHidden())
        QTest.mouseClick(recorder, Qt.MouseButton.LeftButton)
        self.assertTrue(recorder.armed)
        self.assertTrue(self.page.sender.jump_recording)
        # The compact shortcut row shows the cancellation cue beside the recorder (18821b5e8).
        self.assertTrue(escape.isVisibleTo(self.page))
        self.assertEqual(escape.text(), "Esc cancels")
        QTest.keyClick(recorder, Qt.Key.Key_Escape)
        self.assertFalse(recorder.armed)
        self.assertFalse(self.page.sender.jump_recording)
        self.assertTrue(escape.isHidden())
        self.assertEqual(self.path.read_bytes(), before)

    def test_ledger_rows_stay_in_place_while_ways_change(self):
        self.ways()
        row = self.page.crossing_ledger.rows[self.peer]
        self.assertEqual(_picked(row), [])
        self.assertEqual(_corners(row), [])
        self.ways(["corner"])
        self.assertEqual(_corners(row), ["top_left"])
        self.assertIs(row, self.page.crossing_ledger.rows[self.peer])

    def test_the_canvas_replaces_the_side_and_thirds_choices(self):
        self.assertTrue(hasattr(self.page, "atlas_canvas"))
        self.assertFalse(hasattr(self.page, "edge_choice"))
        self.assertFalse(hasattr(self.page, "parts_choice"))

    def test_display_gesture_hint_is_below_the_canvas(self):
        for width, height, compact in ((1400, 1200, False), (820, 700, False),
                                       (640, 600, None), (640, 420, True), (1400, 1200, False)):
            with self.subTest(size=(width, height), compact=compact):
                self.page.resize(width, height)
                self.page.show()
                self.page._select_feature_capability("crossing-overview")
                self.assertTrue(self.page.crossing_page.arranging)
                self._settle_crossing_geometry()
                self.assertEqual(self.page.atlas_canvas_hint.text(),
                                 "Drag to arrange. Click an edge to change it. More tips")
                self.assertIs(self.page.crossing_page._active_capability.controls,
                              self.page.crossing_page.sections['map'][0])
                self.assertTrue(self.page.atlas_canvas.isVisible())
                self.assertTrue(self.page.atlas_canvas_hint.isVisible())
                root = self.page.stack.currentWidget()
                self.assertIs(root, self.page.crossing_deck_scroll)
                self.assertTrue(self.page.crossing_stage.isAncestorOf(self.page.atlas_canvas_hint))
                self.assertTrue(self.page.crossing_page.sections['map'][0].isAncestorOf(self.page.crossing_stage))
                self.assertGreaterEqual(self.page.atlas_canvas_hint.mapTo(root, QPoint()).y(),
                                        self.page.atlas_canvas.mapTo(root, QPoint()).y() + self.page.atlas_canvas.height())

    def test_an_edge_learned_from_a_peer_updates_its_canvas_tile(self):
        page = self.page
        self.ways(["part"])
        old_y = page.atlas_canvas.tiles[self.peer]["y"]
        page._design_peer_caps = lambda: {self.peer: {"settings"}}
        page._on_arrangement(self.peer, "bottom", int(time.time()), self.peer)
        self.assertIn(self.peer, page.atlas_canvas.tiles)
        saved_layout = app_config.load_settings(self.path)["layout"]
        self.assertNotEqual(page.atlas_canvas.tiles[self.peer]["y"], old_y)
        self.assertEqual(page.atlas_canvas.tiles[self.peer]["y"], saved_layout[self.peer]["y"])

    def test_older_peer_status_requires_known_capabilities_and_uses_peer_version(self):
        from PySide6.QtWidgets import QApplication

        settings = app_config.load_settings(self.path)
        settings["peers"][0]["app"] = "Beamer 1.5.2"
        settings["peers"][0]["platform"] = "windows"
        app_config.write_settings(self.path, settings)
        page = self.page
        page._live = lambda _peer: False
        page._pull_peer_fields()
        page._design_peer_caps = lambda: {}
        page._reflect_ways()
        self.assertNotIn("only sees which side", page.crossing_ledger.rows[self.peer].status.text())

        page._design_peer_caps = lambda: {self.peer: frozenset({"settings"})}
        page._reflect_ways()
        self.assertEqual(page.crossing_ledger.rows[self.peer].status.text(), "Beamer 1.5.2 · only sees which side")
        self.assertIn("Windows · Offline", page.atlas_canvas.states[self.peer]["detail"])
        QApplication.processEvents()

    def test_inactive_peer_keeps_a_ledger_row_without_crossing_zones(self):
        settings = app_config.load_settings(self.path)
        settings["peers"][0]["in_use"] = False
        app_config.write_settings(self.path, settings)
        self.page._pull_peer_fields()
        self.assertIn(self.peer, self.page.crossing_ledger.rows)
        self.assertFalse(ways.has_way(app_config.load_settings(self.path), self.peer))
        self.assertFalse(hasattr(self.page, "selected_machine_header"))

    def test_left_out_ledger_row_names_the_peer_and_puts_it_back(self):
        self.page._canvas_left_out(self.peer, True)
        row = self.page.crossing_ledger.rows[self.peer]
        self.assertEqual(row.name.full_text, "Mac")
        self.assertEqual(row.status.text(), "macOS · Left out")
        self.assertEqual(row.leave.text(), "Put back")
        row.leave.click()
        self.assertFalse(app_config.load_settings(self.path)["peers"][0].get("left_out", False))

    def test_computer_detail_refresh_uses_the_selected_peers_shortcut_row(self):
        settings = app_config.load_settings(self.path)
        settings["peers"][0]["jump_key"] = "ctrl+alt+j"
        settings["peers"][0]["shortcut_cycle"] = False
        app_config.write_settings(self.path, settings)
        self.page._pull_peer_fields()

        self.page._crossing_selected = self.page._profile_settings()["machine_id"]
        self.page._refresh_crossing_computer_detail()
        self.assertIn("Jump key: Not set · In switch order", self.page.crossing_computer_detail.text())

        self.page._crossing_selected = self.peer
        self.page._refresh_crossing_computer_detail()
        self.assertIn("Jump key: ctrl+alt+j · Outside switch order",
                      self.page.crossing_computer_detail.text())

    def test_tile_selection_and_saved_corner_are_reflected_in_its_ledger_row(self):
        self.ways(["corner"])
        self.page._choose_machine(self.peer)
        row = self.page.crossing_ledger.rows[self.peer]
        self.assertTrue(row.selected)
        self.assertEqual(_corners(row), ["top_left"])

    def test_crossing_refresh_accepts_an_ordinary_edge_without_a_sentence(self):
        self.ways(["edge"])
        self.page._reflect_ways()
        self.assertEqual(self.page.atlas_canvas.states[self.peer]["state"], "edge")

    def test_crossing_refresh_tolerates_a_pause_row_that_is_not_built_yet(self):
        pause_row = self.page.pause_row
        del self.page.pause_row
        try:
            self.page._reflect_ways()
        finally:
            self.page.pause_row = pause_row

    def test_crossing_refresh_reads_pause_arming_from_the_crossing_state(self):
        self.page._crossing_state_args = lambda: (True, False, False, False, False, False, False, "Mac")
        self.page._reflect_ways()
        self.assertTrue(self.page.pause_button.isHidden())

    def test_zone_canvas_paints_with_a_defined_ink_palette_role(self):
        from PySide6.QtGui import QImage, QPainter
        from zone_painter import ZoneCanvas

        canvas = ZoneCanvas()
        canvas.resize(320, 220)
        image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
        painter = QPainter(image)
        try:
            canvas.render(painter, QPoint())
        finally:
            painter.end()

    def test_text_capabilities_allow_the_shared_contact_state(self):
        from core import protocol
        from core.tests import responder_harness as harness

        settings = app_config.load_settings(self.path)
        second = protocol.id_text(harness.C)
        settings["peers"].append(harness.entry(harness.C, "Linux box", side="right"))
        settings["layout"] = {
            self.page._config.machine_id: {"x": 0, "y": 0, "w": 160, "h": 100},
            self.peer: {"x": 172, "y": 0, "w": 160, "h": 100},
            second: {"x": 332, "y": 0, "w": 160, "h": 100},
        }
        app_config.write_settings(self.path, settings)
        self.page._pull_peer_fields()
        self.page._design_peer_caps = lambda: {self.peer: frozenset({"layout"}),
                                               second: frozenset({"layout"})}
        self.page._reflect_ways()

        self.assertEqual(self.page.atlas_canvas.states[self.peer]["state"], "between")
        self.assertEqual(self.page.atlas_canvas.states[second]["state"], "between")

    def test_corner_can_be_enabled_when_it_is_currently_off(self):
        self.ways(["edge"])
        row = self.page.crossing_ledger.rows[self.peer]
        self.assertEqual(_corners(row), [])
        row.corner_grid.buttons["top_left"].click()
        self.assertEqual(_corners(row), ["top_left"])
        self.assertTrue(app_config.load_settings(self.path)["peers"][0]["ways"]["corner"])

    def test_layout_drop_keeps_the_compiled_side_and_its_stamp(self):
        layout = {self.page._config.machine_id: {"x": 0, "y": 0, "w": 160, "h": 100},
                  self.peer: {"x": 0, "y": -100, "w": 160, "h": 100}}
        self.page._layout_dropped(layout, self.peer)
        saved = app_config.load_settings(self.path)
        entry = next(peer for peer in saved["peers"] if peer["id"] == self.peer)
        self.assertEqual(entry["side"], "top")
        self.assertGreater(entry["side_set_at"], 0)

    def test_edge_off_clears_ledger_segments_and_map_crossing_marks(self):
        self.ways([])
        self.assertEqual(self.page.atlas_canvas.states[self.peer]["state"], "gap")
        row = self.page.crossing_ledger.rows[self.peer]
        self.assertFalse(_contact(row).isChecked())
        self.assertEqual(_picked(row), [])
        self.assertFalse(ways.has_way(app_config.load_settings(self.path), self.peer))

    def test_ledger_edge_text_toggles_the_canonical_zone(self):
        self.ways(["edge"])
        row = self.page.crossing_ledger.rows[self.peer]
        self.assertEqual(_picked(row), list(ways.PARTS))
        _contact(row).click()
        self.assertFalse(ways.has_way(app_config.load_settings(self.path), self.peer))
        _contact(row).click()
        self.assertTrue(ways.has_way(app_config.load_settings(self.path), self.peer))

    def test_ledger_edge_text_turns_parts_off_and_remembers_them(self):
        self.ways(["part"], parts=["start"])
        row = self.page.crossing_ledger.rows[self.peer]
        self.assertEqual(_picked(row), ["start"])
        _contact(row).click()
        self.assertFalse(ways.has_way(app_config.load_settings(self.path), self.peer))
        self.assertEqual(app_config.load_settings(self.path)["peers"][0]["ways"]["thirds"], ["start"])

    def test_gap_ledger_disables_edge_editing_and_never_moves_the_tile(self):
        self.ways([])
        settings = app_config.load_settings(self.path)
        settings["layout"][self.peer] = dict(x=520, y=240, w=160, h=100)
        app_config.write_settings(self.path, settings)
        self.page._pull_peer_fields()
        row = self.page.crossing_ledger.rows[self.peer]
        self.assertIsNone(_contact(row))
        self.assertFalse(any(button.isEnabled() for button in row.corner_grid.buttons.values()))
        current = app_config.load_settings(self.path)
        self.assertEqual(current["layout"][self.peer], settings["layout"][self.peer])
        self.assertFalse(ways.has_way(current, self.peer))

    def test_ledger_and_map_light_the_picked_thirds(self):
        self.ways(["part"], parts=["start"])
        row = self.page.crossing_ledger.rows[self.peer]
        self.assertEqual(_picked(row), ["start"])
        segments = _contact(row).segments
        self.assertTrue(segments["start"].isChecked())
        self.assertFalse(segments["end"].isChecked())
        self.assertEqual(self.page.atlas_canvas.states[self.peer]["thirds"], ["start"])

    def test_overlapping_drop_persists_an_accepted_free_snap(self):
        from core import protocol
        from core.tests import responder_harness as harness
        settings = app_config.load_settings(self.path)
        second = protocol.id_text(harness.C)
        settings["peers"].append(harness.entry(harness.C, "Linux box", side="right"))
        app_config.write_settings(self.path, settings)
        self.page._pull_peer_fields()
        layout = {self.page._config.machine_id: dict(x=0, y=0, w=160, h=100),
                  self.peer: dict(x=160, y=0, w=160, h=100), second: dict(x=160, y=0, w=160, h=100)}
        self.assertTrue(self.page._layout_dropped(layout, second))
        saved = app_config.load_settings(self.path)["layout"]
        self.assertFalse(ways._overlaps(saved[self.peer], saved[second]))
        self.assertEqual(self.page.atlas_canvas.tiles[second], saved[second])

    def test_overlap_without_a_free_snap_restores_the_saved_picture(self):
        from unittest import mock
        from core import ways

        own = self.page._config.machine_id
        saved = app_config.load_settings(self.path)
        overlap = {"x": 0, "y": 0, "w": 160, "h": 100}
        layout = {own: dict(overlap), self.peer: dict(overlap)}
        with mock.patch.object(ways, "snap_position", return_value=dict(overlap)), \
                mock.patch.object(self.page.atlas_canvas, "animate_tile") as animate:
            self.assertFalse(self.page._layout_dropped(layout, self.peer))
        animate.assert_not_called()
        self.assertEqual(app_config.load_settings(self.path), saved)
        self.assertIn("cannot connect", self.page.atlas_canvas.accessibleDescription())

    def test_shelved_position_does_not_block_a_drop_and_is_remembered(self):
        from core import protocol
        from core.tests import responder_harness as harness

        settings = app_config.load_settings(self.path)
        shelf = protocol.id_text(harness.C)
        settings["peers"].append(harness.entry(harness.C, "Shelf", side="right", left_out=True))
        tile = {"x": 160, "y": 0, "w": 160, "h": 100}
        settings["layout"] = {self.page._config.machine_id: {"x": 0, "y": 0, "w": 160, "h": 100},
                              self.peer: {"x": -160, "y": 0, "w": 160, "h": 100}, shelf: tile}
        app_config.write_settings(self.path, settings)
        self.page._pull_peer_fields()
        layout = {key: dict(value) for key, value in settings["layout"].items()}
        layout[self.peer] = tile
        self.assertTrue(self.page._layout_dropped(layout, self.peer))
        saved = app_config.load_settings(self.path)
        self.assertEqual(saved["layout"][shelf], tile)
        self.assertEqual(saved["layout"][self.peer], tile)
        self.assertEqual(self.page.atlas_canvas.states[self.peer]["state"], "edge")

    def test_shared_layout_accepts_shelved_overlap_and_named_paired_third_party(self):
        from core import protocol, settings_sync
        from core.tests import responder_harness as harness

        settings = app_config.load_settings(self.path)
        shelf = protocol.id_text(harness.C)
        foreign = protocol.id_text(bytes(range(110, 126)))
        next(entry for entry in settings["peers"] if entry["id"] == self.peer)["paired_with"] = [foreign]
        settings["peers"].append(harness.entry(harness.C, "Shelf", side="right", left_out=True))
        app_config.write_settings(self.path, settings)
        self.page._pull_peer_fields()
        self.page._peer_caps = lambda: {harness.B: {"layout"}}
        tile = {"x": 160, "y": 0, "w": 160, "h": 100}
        layout = {self.page._config.machine_id: {"x": 0, "y": 0, "w": 160, "h": 100},
                  self.peer: tile, shelf: tile,
                  foreign: {"x": 320, "y": 0, "w": 160, "h": 100, "name": "Test box"}}
        layout_stamp = int(time.time()) + 100
        data = settings_sync.message_data(False, 100, {}, by=self.peer,
                    layout_state={"set_at": layout_stamp, "by": self.peer, "tiles": layout})
        self.page._on_settings(self.peer, data)
        saved = app_config.load_settings(self.path)
        self.assertEqual(set(saved["layout"]), set(layout))
        for peer, tile in layout.items():
            expected = {key: tile[key] for key in ("x", "y", "w", "h")}
            self.assertEqual({key: saved["layout"][peer][key] for key in expected}, expected)
        self.assertNotIn("vouched_by", saved["layout"][foreign])
        self.assertGreaterEqual(saved["layout_set_at"], layout_stamp)

    def test_shared_layout_gap_tells_an_older_peer_its_way_back_changed(self):
        from core import protocol, settings_sync
        from core.tests import responder_harness as harness

        settings = app_config.load_settings(self.path)
        source = protocol.id_text(harness.C)
        settings["peers"][0].update(side_set_at=100, side_by=self.page._config.machine_id)
        settings["peers"].append(harness.entry(harness.C, "Source", side="left"))
        app_config.write_settings(self.path, settings)
        self.ways(["edge"])
        self.page._peer_caps = lambda: {harness.C: {"layout"}, harness.B: {"settings"}}
        sent = []
        self.page._send_to = lambda peer, message: sent.append((peer, message)) or True
        layout = {self.page._config.machine_id: {"x": 0, "y": 0, "w": 160, "h": 100},
                  self.peer: {"x": 200, "y": 0, "w": 160, "h": 100},
                  source: {"x": -200, "y": 0, "w": 160, "h": 100}}
        data = settings_sync.message_data(False, 100, {}, by=source,
                    layout_state={"set_at": app_config.load_settings(self.path).get("layout_set_at", 0) + 1,
                                  "by": source, "tiles": layout})
        self.page._on_settings(source, data)
        arrangements = [message["data"] for peer, message in sent
                        if peer == harness.B and message["type"] == protocol.MSG_ARRANGEMENT]
        self.assertEqual(len(arrangements), 1)
        self.assertFalse(arrangements[0]["way_back"])

    def test_shared_picture_keeps_a_named_machine_listed_by_the_source_after_a_drop(self):
        from core import protocol, settings_sync
        from core.tests import responder_harness as harness

        foreign = protocol.id_text(harness.C)
        settings = app_config.load_settings(self.path)
        next(entry for entry in settings["peers"] if entry["id"] == self.peer)["paired_with"] = [foreign]
        app_config.write_settings(self.path, settings)
        self.page._peer_caps = lambda: {harness.B: {"layout"}}
        layout = {self.page._config.machine_id: {"x": 0, "y": 0, "w": 160, "h": 100},
                  self.peer: {"x": 160, "y": 0, "w": 160, "h": 100},
                  foreign: {"x": 320, "y": 0, "w": 160, "h": 100, "name": "Test box"}}
        data = settings_sync.message_data(False, 100, {}, by=self.peer,
                    layout_state={"set_at": settings.get("layout_set_at", 0) + 1,
                                  "by": self.peer, "tiles": layout})
        self.page._on_settings(self.peer, data)
        named_foreign = layout[foreign]
        self.assertEqual(self.page.atlas_canvas.tiles[foreign], named_foreign)
        self.assertEqual(self.page.atlas_canvas.labels[foreign], "Test box")
        dropped = {key: dict(tile) for key, tile in self.page.atlas_canvas.tiles.items()}
        dropped[self.peer]["x"] = 160
        self.assertTrue(self.page._layout_dropped(dropped, self.peer))
        self.assertEqual(app_config.load_settings(self.path)["layout"][foreign], named_foreign)

    def test_crossing_map_drops_the_rc7_ghost_tile_reproduction(self):
        from core import protocol, settings_sync
        from core.tests import responder_harness as harness

        settings = app_config.load_settings(self.path)
        own = settings["machine_id"]
        pc = self.peer
        laptop = protocol.id_text(harness.C)
        phone, box, old_pc = (protocol.id_text(bytes([value]) * 16) for value in (11, 12, 13))
        next(entry for entry in settings["peers"] if entry["id"] == pc).update(
            left_out=True, paired_with=[phone, box])
        settings["peers"].append(harness.entry(harness.C, "Laptop", paired_with=[old_pc]))
        settings["peers"].append(harness.entry(phone, "Phone", platform="ios", port=0, token="t" * 43))
        settings["layout"].update({
            laptop: {"x": 172, "y": 0, "w": 160, "h": 100},
            phone: {"x": 344, "y": 0, "w": 160, "h": 100, "vouched_by": pc},
            box: {"x": 516, "y": 0, "w": 160, "h": 100, "vouched_by": pc},
            old_pc: {"x": 688, "y": 0, "w": 160, "h": 100, "vouched_by": laptop},
        })
        app_config.write_settings(self.path, settings)
        self.page._pull_peer_fields()
        source_id = protocol.read_id(laptop)
        self.page._peer_caps = lambda: {source_id: {"settings", "layout"}}
        self.page._design_peer_caps = lambda: {laptop: {"settings", "layout"}}
        incoming = dict(settings["layout"])
        data = settings_sync.message_data(False, 100, {}, by=laptop,
                    layout_state={"set_at": settings.get("layout_set_at", 0) + 1,
                                  "by": laptop, "tiles": incoming})

        self.page._on_settings(laptop, data)
        self.page._reflect_ways()

        self.assertTrue({phone, box, old_pc}.isdisjoint(self.page.atlas_canvas.tiles))

    def test_drop_to_a_gap_tells_the_peer_its_way_back_changed(self):
        from core import protocol

        settings = app_config.load_settings(self.path)
        settings["peers"][0].update(side_set_at=100, side_by=self.page._config.machine_id)
        app_config.write_settings(self.path, settings)
        self.ways(["edge"])
        sent = []
        self.page._send_to = lambda peer, message: sent.append(message) or True
        layout = {self.page._config.machine_id: {"x": 0, "y": 0, "w": 160, "h": 100},
                  self.peer: {"x": 200, "y": 0, "w": 160, "h": 100}}
        self.page._layout_dropped(layout, self.peer)
        arrangements = [message["data"] for message in sent if message["type"] == protocol.MSG_ARRANGEMENT]
        self.assertEqual(len(arrangements), 1)
        self.assertFalse(arrangements[0]["way_back"])

    def test_snap_radius_is_twelve_display_pixels(self):
        self.page.atlas_canvas._scale = 0.5
        layout = {self.page._config.machine_id: {"x": 0, "y": 0, "w": 160, "h": 100},
                  self.peer: {"x": 180, "y": 17, "w": 160, "h": 100}}
        self.page._layout_dropped(layout, self.peer)
        self.assertEqual(app_config.load_settings(self.path)["layout"][self.peer]["x"], 160)

    def test_own_tile_rename_hint_is_visible(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        canvas = self.page.atlas_canvas
        canvas.resize(720, 260)
        own = canvas.tile_rect(self.page._config.machine_id).center().toPoint()
        QTest.mouseDClick(canvas, Qt.MouseButton.LeftButton, pos=own)
        self.assertIn("Computers", canvas.accessibleDescription())

    def test_rename_does_not_save_a_duplicate_names_display_suffix(self):
        from core.tests import responder_harness as harness

        settings = app_config.load_settings(self.path)
        settings["peers"][0]["label"] = "Studio"
        settings["peers"].append(harness.entry(harness.C, "Other", label="Studio", side="left"))
        app_config.write_settings(self.path, settings)
        self.page._pull_peer_fields()
        self.page._select_page('crossing')
        self.page._select_crossing_computer(self.page._config.machine_id)
        self._settle_crossing_geometry()
        canvas = self.page.atlas_canvas
        self.assertTrue(canvas.isVisibleTo(self.page))
        self.assertIn(self.peer, canvas.tiles)
        self.assertNotIn(self.peer, canvas.shelf_ids)
        self.assertFalse(canvas.remote)
        self.assertFalse(canvas.read_only)
        self.assertNotEqual(self.peer, canvas._own_id())
        self.assertEqual(canvas.rename_values[self.peer], 'Studio')
        before = self.path.read_bytes()
        canvas.selected = self.peer
        canvas.setFocus()
        QTest.keyClick(canvas, Qt.Key.Key_F2)
        self._settle_crossing_geometry()
        self.assertEqual(self.page._page, 'computers')
        self.assertEqual(self.path.read_bytes(), before)
        entry = next(peer for peer in settings['peers'] if peer['id'] == self.peer)
        row = self.page.machines.rows[entry['token']]
        self.assertEqual(row._entry['id'], self.peer)
        scroll = self.page.stack.currentWidget()
        scroll.ensureWidgetVisible(row.rename_button)
        self._settle_crossing_geometry()
        self.assertTrue(row.rename_button.isVisibleTo(self.page))
        self.assertFalse(row.rename_button.visibleRegion().isEmpty())
        QTest.mouseClick(row.rename_button, Qt.MouseButton.LeftButton, pos=row.rename_button.rect().center())
        self._settle_crossing_geometry()
        self.assertTrue(row.rename_edit.isVisibleTo(self.page))
        self.assertEqual(row.rename_edit.text(), 'Studio')
        QTest.keyClick(row.rename_edit, Qt.Key.Key_Return)
        self._settle_crossing_geometry()
        peers = app_config.load_settings(self.path)['peers']
        self.assertEqual(next(peer for peer in peers if peer['id'] == self.peer)['label'], 'Studio')

    def test_left_out_ledger_keys_tick_can_leave_the_shortcut_cycle(self):
        self.page._canvas_left_out(self.peer, True)
        self.page._set_shortcut_goes_to("ticked")
        row = self.page.crossing_ledger.rows[self.peer]
        row.cycle.setChecked(False)
        self.assertFalse(app_config.load_settings(self.path)["peers"][0]["shortcut_cycle"])

    def test_machine_row_cycle_tick_saves_and_updates_the_tile(self):
        self.page._set_shortcut_goes_to("ticked")
        row = next(iter(self.page.machines.rows.values()))
        self.assertFalse(row.shortcut_cycle.isHidden())
        row.shortcut_cycle.setChecked(False)
        self.assertFalse(app_config.load_settings(self.path)["peers"][0]["shortcut_cycle"])
        self.assertFalse(self.page.atlas_canvas.cycle[self.peer])

    def test_dormant_map_tile_keeps_its_offline_ledger_row(self):
        self.page._gone = lambda peer: peer == self.peer
        self.page._reflect_ways()
        self.assertIn(self.peer, self.page.atlas_canvas.shelf_ids)
        row = self.page.crossing_ledger.rows[self.peer]
        self.assertIn("Offline, ways kept", row.status.text())
        self.assertFalse(hasattr(self.page, "left_out_shelf"))

    def test_layout_drop_refusal_persists_the_animated_free_position(self):
        from core import protocol, ways
        from core.tests import responder_harness as harness

        settings = app_config.load_settings(self.path)
        second = protocol.id_text(harness.C)
        settings["peers"].append(harness.entry(harness.C, "Linux box", side="right"))
        app_config.write_settings(self.path, settings)
        self.page._pull_peer_fields()
        layout = {self.page._config.machine_id: {"x": 0, "y": 0, "w": 160, "h": 100},
                  self.peer: {"x": 172, "y": 0, "w": 160, "h": 100},
                  second: {"x": 172, "y": 0, "w": 160, "h": 100}}
        self.page._layout_dropped(layout, second)
        saved = app_config.load_settings(self.path)["layout"]
        self.assertFalse(ways._overlaps(saved[self.peer], saved[second]))

    def test_the_crossing_line_gives_the_first_reason_nothing_can_cross(self):
        line = pages_win.crossing_state_sentence
        self.assertTrue(line(False, False, False, False, True, False, None).startswith("Not paired yet"))
        self.assertTrue(line(True, False, True, False, True, False, None).startswith("Waiting to hear from the other computer"))
        self.assertTrue(line(True, True, False, False, True, False, None).startswith("This computer does not drive the other computer"))
        self.assertTrue(line(True, True, True, False, True, False, None).startswith("Not connected to the other computer"))
        self.assertTrue(line(True, True, True, True, False, False, None).startswith("Only the shortcut"))
        self.assertTrue(line(True, True, True, True, True, True, None).startswith("Pauses pointer crossing"))
        self.assertEqual(line(True, True, True, True, True, False, "Keynote"),
                         "Held: an app is full screen.")
        self.assertEqual(line(True, True, True, True, True, False, None), "On. Pause it to lean on an edge without switching.")

    def test_the_crossing_line_names_the_machine_it_is_given(self):
        line = pages_win.crossing_state_sentence
        self.assertTrue(line(True, True, True, False, True, False, None, "Studio Mac").startswith("Not connected to Studio Mac"))
        self.assertIn("Studio Mac", line(True, False, True, False, True, False, None, "Studio Mac"))
        self.assertIn("Studio Mac", line(True, True, False, False, True, False, None, "Studio Mac"))
        self.assertIn("pair a computer", line(False, False, False, False, True, False, None, "Studio Mac"))

    def test_a_reason_shows_even_when_only_the_shortcut_is_on(self):
        self.assertTrue(pages_win.crossing_state_blocked(False, True, True, True))
        self.assertTrue(pages_win.crossing_state_blocked(True, False, True, True))
        self.assertTrue(pages_win.crossing_state_blocked(True, True, False, True))
        self.assertTrue(pages_win.crossing_state_blocked(True, True, True, False))
        self.assertFalse(pages_win.crossing_state_blocked(True, True, True, True))

    def test_no_learned_edge_is_not_described_as_the_right_edge(self):
        summary = pages_win.ways_summary(["edge"], "", ["middle"], "top_right", "Right Ctrl", "double_tap")
        self.assertNotIn("right edge", summary)
        self.assertTrue(summary.startswith("Nothing moves input to the other computer until"))
        self.assertIn("the whole right edge", pages_win.ways_summary(["edge"], "right", ["middle"], "top_right", "Right Ctrl", "double_tap"))



class RedactTests(unittest.TestCase):
    def test_hides_ip_and_hardware_addresses_only_when_asked(self):
        line = "MacBook Pro at 192.0.2.10:24820, woken by 02-1A-2B-3C-0D-4E"
        self.assertEqual(pages_win.redact(line, False), line)
        self.assertEqual(pages_win.redact(line, True), "MacBook Pro at •••, woken by •••")
        self.assertEqual(pages_win.redact("Ready on TCP port 24820", True), "Ready on TCP port 24820")

    def test_hide_addresses_removes_a_hostname_and_ip_without_dns(self):
        hostname = "fixture-host.example.test"
        address = "192.0.2.42"
        with mock.patch.object(socket, "gethostname", return_value=hostname):
            shown = pages_win.redact(f"{hostname} at {address}", True)
        self.assertNotIn(hostname, shown)
        self.assertNotIn(address, shown)


@unittest.skipIf(QApplication is None, "requires PySide6")
class DesignStickyTests(unittest.TestCase):
    def test_sanity7_saved_designs_keeps_its_full_label_at_narrow_widths(self):
        from PySide6.QtCore import QCoreApplication, QEvent
        import theme
        self.addCleanup(theme.set_dark, theme.is_dark())
        for appearance in ("dark", "light"):
            self.window._apply_appearance(appearance)
            for width in (640, 900, 1200):
                self.window.resize(width, 950)
                for _ in range(6):
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                    self.app.processEvents()
                button = next(capability.controls for _item, capability in self.window._page_ledgers["design"]._records
                              if capability.key == "saved-designs")
                self.assertGreaterEqual(button.width(), button.sizeHint().width(), (appearance, width))
                self.assertLessEqual(button.height(), button.sizeHint().height() + 2, (appearance, width))

    def test_sanity7_selected_family_label_keeps_readable_foreground(self):
        from PySide6.QtGui import QPalette
        from tools.render_colour_choices import relative_luminance
        import theme
        self.addCleanup(theme.set_dark, theme.is_dark())
        for appearance in ("dark", "light"):
            self.window._apply_appearance(appearance)
            self.window.glow_style_choice.set_value("glow")
            button = self.window.glow_style_choice._family_buttons["Glow"]
            self.assertTrue(button.isChecked())
            for enabled in (True, False):
                button.setEnabled(enabled)
                self.app.processEvents()
                group = QPalette.ColorGroup.Active if enabled else QPalette.ColorGroup.Disabled
                foreground = button.title.palette().color(group, QPalette.ColorRole.WindowText)
                low, high = sorted(relative_luminance(colour.getRgb()[:3])
                                   for colour in (foreground, QColor(theme.colour("panel"))))
                self.assertGreaterEqual((high + .05) / (low + .05), 4.5, (appearance, enabled))

    def setUp(self):
        import tempfile
        from pathlib import Path
        from test_settings_layout_acceptance import SyntheticWindow, responder_harness, write_synthetic_settings
        self.app = QApplication.instance() or QApplication([])
        import kvm_bridge_win
        import theme
        self.enterContext(mock.patch.object(theme, "watch_system"))
        self.enterContext(mock.patch.object(kvm_bridge_win, "_NATIVE_PLATFORM", "offscreen"))
        self.enterContext(mock.patch.object(kvm_bridge_win.capture_win.Hooks, "start",
                                           side_effect=AssertionError("native capture forbidden")))
        theme.init_fonts()
        self.app.setFont(theme.font(theme.TYPE["body"]))
        self.folder = tempfile.TemporaryDirectory()
        with mock.patch.object(responder_harness, "free_port", return_value=24820):
            self.window = SyntheticWindow(write_synthetic_settings(Path(self.folder.name)),
                                          input_controller_available=False)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window._select_page("design")
        self.window.glow_style_choice.disclosure.setChecked(True)
        self.window.glow_style_choice.category_buttons["All"].click()
        self.window.show()
        ledger = self.window._page_ledgers["design"]
        ledger.select("animation-styles")
        if hasattr(ledger, "register"):
            ledger.register.scrollToItem(ledger.register.currentItem())
        else:
            self.assertTrue(ledger.sections["animation-styles"].isAncestorOf(self.window.glow_style_choice.view))
            ledger.scroll.ensureWidgetVisible(self.window.design_picker)
        QTest.qWait(180)
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def tearDown(self):
        self.window.tile_hover.stop()
        self.window.server.stop()
        if self.window.beam_endpoint is not None and self.window.beam_endpoint.runtime is not None:
            self.window.beam_endpoint.runtime.close()
        self.window._closing = True
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.folder.cleanup()

    def test_target_menu_remeasures_crossings_added_after_first_show(self):
        from PySide6.QtWidgets import QStyle, QStyleOptionComboBox
        from core import protocol
        from core.tests import responder_harness

        peer = protocol.id_text(responder_harness.B)
        settings = {**self.window._crossing_settings(),
                    "peers": [{"id": peer, "side": "right", "ways": {"edge": True}}], "zones": []}
        with mock.patch.object(self.window, "_crossing_machines", return_value=[(peer, "Windows PC")]), \
                mock.patch.object(self.window, "_crossing_settings", return_value=settings):
            self.window._refresh_design_targets()
            choice = self.window.design_target_choice
            expected = ["All crossings without a custom design", "right edge → Windows PC"]
            for appearance in ("dark", "light"):
                self.window._apply_appearance(appearance)
                for width in (640, 900, 1120):
                    self.window.resize(width, 900)
                    for _ in range(6):
                        self.app.processEvents()
                    with self.subTest(appearance=appearance, width=width):
                        self.assertEqual([title for _value, title in choice.choices], expected)
                        for button in choice.buttons:
                            self.assertGreaterEqual(button.height(), button.heightForWidth(button.width()))
                            self.assertGreaterEqual(button.x(), 0)
                            self.assertLessEqual(button.x() + button.width(), choice.width())

    def test_flat_gallery_preserves_tiles_and_focus_without_a_duplicate_featured_strip(self):
        choice = self.window.glow_style_choice
        self.assertTrue(choice.disclosure.isHidden())
        self.assertTrue(choice.featured_scroll.isHidden())
        self.assertTrue(choice.featured_intensity.isHidden())
        self.assertEqual(choice.featured_buttons, {})
        self.assertEqual(choice._featured_previews, {})
        self.assertTrue(choice.content.isVisible())
        buttons = dict(choice._family_buttons)
        button = buttons["Pointer handoff"]
        button.setFocus()
        # DontShowOnScreen retains local focus while preventing desktop activation.
        self.assertIs(self.window.focusWidget(), button)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertEqual(choice.value, "shadow_handoff")
        self.assertIn("shadow_handoff", choice._seen_styles)
        self.assertEqual(choice._family_buttons, buttons)
        self.assertIs(self.window.focusWidget(), button)
        choice._refresh_featured()
        self.assertTrue(choice.featured_scroll.isHidden())
        self.assertEqual(choice._featured_previews, {})

    def test_shuffle_tile_selects_favourites_all_styles_or_off(self):
        choice = self.window.glow_style_choice
        calls = []
        choice._on_shuffle = calls.append
        choice._favourites = {"Two portals", "Selvedge"}
        choice._choose_shuffle("favourites")
        self.assertEqual(calls[-1], ["two_portals", "thread", "weave", "jacquard"])
        choice._choose_shuffle("all")
        self.assertIsNone(calls[-1])
        choice._choose_shuffle("off")
        self.assertEqual(calls[-1], [])

    def test_preview_scrolls_with_the_page_so_it_never_covers_the_first_family_row(self):
        for width in (640, 900, 1440):
            with self.subTest(width=width):
                self.window.resize(width, 1400)
                for _ in range(6):
                    QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                    self.app.processEvents()
                stage = self.window.design_preview_stage
                page = self.window.stack.currentWidget()
                scroll = page if isinstance(page, QScrollArea) else page.findChild(QScrollArea)
                self.assertGreater(scroll.viewport().height(), 80)
                self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
                scroll.verticalScrollBar().setValue(0)
                self.app.processEvents()
                before = stage.mapTo(self.window, QPoint(0, 0))
                self.assertLessEqual(stage.mapTo(scroll.viewport(), QPoint()).y(), scroll.viewport().height())
                self.assertTrue(scroll.widget().rect().contains(
                    stage.rect().translated(stage.mapTo(scroll.widget(), QPoint()))))
                scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
                self.app.processEvents()
                after = stage.mapTo(self.window, QPoint(0, 0))
                self.assertEqual(after.x(), before.x())
                self.assertEqual(before.y() - after.y(), scroll.verticalScrollBar().maximum())
                self.assertTrue(scroll.widget().isAncestorOf(stage))
                output = os.environ.get("BEAMER_DESIGNSTICKY_CAPTURE_DIR")
                if output and width == 900:
                    self.assertTrue(page.grab().save(os.path.join(output, "qt-pinned.png")))

    def test_short_design_page_scrolls_the_stage_with_its_controls(self):
        self.window.resize(640, 420)
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()
        stage = self.window.design_preview_stage
        scroll = self.window.stack.currentWidget().findChild(QScrollArea)
        self.assertTrue(scroll.widget().isAncestorOf(stage))
        self.assertGreater(scroll.viewport().height(), 80)
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        scroll.verticalScrollBar().setValue(0)
        before = stage.mapTo(self.window, QPoint())
        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        self.app.processEvents()
        self.assertLess(stage.mapTo(self.window, QPoint()).y(), before.y())

    def test_stage_leaves_other_pages_and_returns_once(self):
        stage = self.window.design_preview_stage
        for _ in range(2):
            self.window._select_page("app")
            self.app.processEvents()
            self.assertFalse(stage.isVisible())
            self.window._select_page("design")
            self.app.processEvents()
            self.assertTrue(stage.isVisible())
            self.assertIs(self.window.design_preview_stage, stage)

    def test_gallery_uses_its_editor_column_and_a_single_accessible_chip_row(self):
        choice = self.window.glow_style_choice
        for width in (640, 900, 1440):
            with self.subTest(width=width):
                self.window.resize(width, 900)
                for _ in range(6):
                    self.app.processEvents()
                owner = self.window._page_ledgers['design'].sections['animation-styles']
                self.assertIs(choice.view.parentWidget(), owner)
                self.assertEqual(choice.view.width(), owner.contentsRect().width())
                self.assertTrue(choice.search.isHidden())
                self.assertTrue(choice.heading.isHidden())
                buttons = tuple(choice.category_buttons.values())
                self.assertEqual(len({button.y() for button in buttons}), 1)
                self.assertLessEqual(buttons[-1].geometry().right(), choice.category_bar.width())
                for category, button in choice.category_buttons.items():
                    self.assertEqual(button.accessibleName(), category)
                    self.assertEqual(button.toolTip(), category)
                self.assertEqual([button.text() for button in buttons], ["All", "Favourites"])

    def test_gallery_layout_is_stable_until_columns_or_visible_families_change(self):
        choice = self.window.glow_style_choice
        choice._layout_family_cards()
        with mock.patch.object(choice.family_grid, "removeWidget", wraps=choice.family_grid.removeWidget) as remove:
            choice._layout_family_cards()
            choice._layout_family_cards()
            remove.assert_not_called()
            choice.search.setText("Selvedge")
            self.assertGreater(remove.call_count, 0)

    def test_stage_keeps_preview_above_selected_details_in_the_same_column(self):
        self.window.resize(1440, 900)
        for _ in range(6):
            self.app.processEvents()
        picture = self.window.preview_frame
        details = self.window.design_preview_details
        self.assertGreater(details.y(), picture.geometry().bottom())
        self.assertAlmostEqual(picture.width(), details.width(), delta=4)
        import tokens
        self.assertEqual(self.window.effect_preview.height(),
                         round(picture.width() / tokens.DESIGN_EDITOR_PREVIEW_ASPECT))
        self.assertTrue(details.isAncestorOf(self.window.effect_name))
        self.assertTrue(details.isAncestorOf(self.window.replay_preview))

    def test_gallery_selects_a_family_and_reveals_only_its_intensities(self):
        choice = self.window.glow_style_choice
        choice.set_value("glow")
        with mock.patch.object(choice, "_on_change") as save:
            choice._family_buttons["Membrane"].click()
            self.assertEqual(choice.value, "film")
            save.assert_called_once_with()
        self.assertEqual([family for family, (row, _slider, _readout) in choice._adjustments.items() if not row.isHidden()],
                         ["Membrane"])
        row, slider, readout = choice._adjustments["Membrane"]
        QTest.keyClick(slider, Qt.Key.Key_Right)
        self.assertEqual(choice.value, "rupture")
        self.assertEqual(readout.text(), "Rupture")
        choice._family_buttons["Membrane"].click()
        self.assertEqual(choice.value, "rupture", "Selecting the saved family preserves its intensity")
        portals = choice._family_entries["Two portals"][0][0]
        choice.set_value(portals)
        self.assertFalse(any(not row.isHidden() for row, _slider, _readout in choice._adjustments.values()))
        choice.set_enabled(False)
        choice._family_buttons["Membrane"].click()
        self.assertEqual(choice.value, portals)
        self.assertFalse(choice._family_buttons["Membrane"].isChecked())
        self.assertTrue(choice._family_buttons["Two portals"].isChecked())

    def test_gallery_stars_filter_and_repack_without_saving_the_design(self):
        choice = self.window.glow_style_choice
        for _card, star, _preview in choice._family_cards.values():
            if star.isChecked():
                star.click()
        saved = choice.value
        card, star, _preview = choice._family_cards["Selvedge"]
        with mock.patch.object(choice, "_on_change") as save:
            QTest.mouseClick(star, Qt.MouseButton.LeftButton)
            self.assertTrue(star.isChecked())
            self.assertEqual(star.accessibleName(), "Remove Selvedge from favourites")
            choice.category_buttons["Favourites"].click()
            self.assertEqual([name for name, (tile, _star, _picture) in choice._family_cards.items()
                              if not tile.isHidden()], ["Selvedge"])
            # Row 0 holds Selvedge's type heading and the lone card starts in the first column.
            self.assertEqual(choice.family_grid.getItemPosition(choice.family_grid.indexOf(card)),
                             (1, 0, 1, 1))
            star.click()
            self.assertTrue(choice.empty.isVisible())
            self.assertEqual(choice.value, saved)
            save.assert_not_called()

    def test_gallery_reuses_only_the_visible_tile_previews_and_stops_when_hidden(self):
        from effect_previews import LibraryPreview
        choice = self.window.glow_style_choice
        pictures = [picture for _card, _star, picture in choice._family_cards.values()]
        self.assertEqual(set(pictures), set(choice.group_previews.values()))
        self.assertEqual(set(choice.view.findChildren(LibraryPreview)), set(pictures))
        self.assertEqual(choice._featured_previews, {})
        cached = dict(choice.group_previews)
        choice._refresh_featured()
        self.app.processEvents()
        for key, picture in cached.items():
            self.assertIs(choice.group_previews[key], picture)
            picture.setAccessibleDescription("preview remains alive")
            self.assertTrue(choice.view.isAncestorOf(picture))
        self.assertEqual(choice.list.findChildren(LibraryPreview), [])
        self.assertTrue(choice.list.isHidden())
        self.assertTrue(choice._gallery_timer.isActive())
        hovered = next(iter(choice._family_cards.values()))[0]
        pointer = hovered.mapToGlobal(hovered.rect().center())
        with mock.patch("effect_library.system_reduced_motion", return_value=False), \
             mock.patch("effect_library.QCursor.pos", return_value=pointer), \
             mock.patch("effect_library.on_screen", side_effect=lambda picture: picture is pictures[0]):
            choice._gallery_tick()
        self.assertIsNotNone(pictures[0].playing_since)
        self.assertTrue(all(picture.playing_since is None for picture in pictures[1:]))
        with mock.patch("effect_library.system_reduced_motion", return_value=True):
            choice._gallery_tick()
        self.assertTrue(all(picture.playing_since is None for picture in pictures))
        self.window._select_page("app")
        self.app.processEvents()
        self.assertFalse(choice._gallery_timer.isActive())
        self.assertTrue(all(picture.playing_since is None for picture in pictures))

    def test_gallery_categories_match_the_selected_gallery_direction(self):
        for choice in (self.window.glow_style_choice, self.window.switch_style_choice):
            self.assertEqual(tuple(choice.category_buttons), ("All", "Favourites"))
        self.assertIn("Glow", self.window.glow_style_choice._family_cards)
        self.assertIn("Beam", self.window.glow_style_choice._family_cards)
        self.assertNotIn("Light", self.window.glow_style_choice._family_cards)
        self.assertIn("Same as crossing", self.window.switch_style_choice._family_cards)
        self.assertIn("Ring", self.window.switch_style_choice._family_cards)
        self.assertNotIn("Simple", self.window.switch_style_choice._family_cards)

    def test_narrow_preview_keeps_renderer_and_wayland_warnings_visible(self):
        self.window.resize(640, 640)
        self.window._effects_failed = True
        with mock.patch.object(platform_parts, "WAYLAND", False):
            self.window._reflect_look()
        for _ in range(4):
            self.app.processEvents()
        self.assertTrue(self.window.effect_note.isVisible())
        self.assertIn("effects stopped working", self.window.effect_note.text())
        import tokens
        self.assertEqual(self.window.effect_preview.height(),
                         round(self.window.preview_frame.width() / tokens.DESIGN_EDITOR_PREVIEW_ASPECT))
        self.window._effects_failed = False
        with mock.patch.object(platform_parts, "WAYLAND", True), mock.patch.dict(os.environ, {"DISPLAY": ""}):
            self.window._reflect_look()
            self.app.processEvents()
            self.assertTrue(self.window.effect_note.isVisible())
            self.assertIn("On Wayland", self.window.effect_note.text())
        self.window._reflect_look()

    def test_shake_moment_keeps_its_status_and_effect_readouts(self):
        self.window.shake_home_switch.setChecked(False)
        with mock.patch.object(platform_parts, "WAYLAND", False):
            self.window._design_moment_changed("shake")
            self.window._reflect_look()
        self.assertEqual(self.window.design_scope.text(), "Shake")
        self.assertIn("Shake to come home is off", self.window.effect_note.text())
        self.assertTrue(self.window.effect_name.text())

    def test_returning_to_crossing_refreshes_the_selected_override(self):
        with mock.patch.object(self.window, "_design_target_changed",
                               wraps=self.window._design_target_changed) as refresh:
            self.window._design_moment_changed("switch")
            self.window._design_moment_changed("crossing")
        self.assertEqual(refresh.call_count, 1)

    def test_changing_design_moment_discards_the_previous_custom_colour(self):
        self.window._custom_colour_spec = "#123456"
        self.window._design_moment_changed("switch")
        self.assertIsNone(self.window._custom_colour_spec)

    def test_shake_moment_shows_the_production_particle_preview(self):
        self.window.shake_animation_choice.set_value("cloud-dust")
        self.window._design_moment_changed("shake")
        self.assertEqual(self.window.shake_preview.animation, "cloud-dust")
        self.assertFalse(self.window.shake_preview.isHidden())
        self.assertTrue(self.window.effect_preview.isHidden())

    def test_reflect_look_updates_family_previews_for_the_current_mode_and_palette(self):
        choice = self.window.switch_style_choice
        picture = next(iter(choice.group_previews.values()))
        self.window._design_scope = "switch"
        self.window._reflect_look()
        self.assertTrue(picture.switching)
        self.assertEqual(tuple(picture.palette), tuple(app_config.palette_colours(
            self.window._selected_glow_colour())))

    def test_refreshing_targets_preserves_shortcut_scope_and_global_design(self):
        self.window._selected_design_crossing = ("peer", "edge:right")
        self.window._design_scope = "switch"
        before = dict(self.window._config.crossing_designs)
        self.window._refresh_design_targets()
        self.assertEqual(self.window._design_scope, "switch")
        self.assertEqual(self.window._config.crossing_designs, before)

    def test_shortcut_scope_does_not_write_a_crossing_override(self):
        self.window._selected_design_crossing = ("peer", "edge:right")
        self.window._design_scope = "switch"
        before = dict(self.window._config.crossing_designs)
        with mock.patch.object(self.window, "_persist"), \
             mock.patch.object(self.window, "_hide_crossing"), \
             mock.patch("kvm_bridge_win.set_divisor"):
            self.window._apply_look()
        self.assertEqual(self.window._config.crossing_designs, before)

    def test_simple_family_uses_effect_names_and_refreshes_its_visible_detail(self):
        choice = self.window.switch_style_choice
        choice.disclosure.setChecked(True)
        choice.category_buttons["All"].click()
        choice.set_value("match")
        self.window._design_moment_changed("switch")
        self.assertEqual(choice._family_buttons["Same as crossing"].title.text(), "Same as crossing")
        self.assertEqual(choice._family_buttons["Ring"].title.text(), "Ring")
        self.window.glow_style_choice.set_value("beam")
        self.window._reflect_look()
        self.assertEqual(choice._family_buttons["Same as crossing"].title.text(), "Same as crossing")
        self.assertEqual(choice._family_buttons["Same as crossing"].accessibleDescription(), "Plays Beam")
        # The detail reaches assistive technology only; the tile caption carries no second line.
        self.assertTrue(choice._family_buttons["Same as crossing"].metadata.isHidden())
        self.assertEqual(choice._family_buttons["Same as crossing"].metadata.text(), "")
        self.assertTrue(choice._family_buttons["Same as crossing"].isVisible())
        self.assertTrue(choice._family_tiers["Same as crossing"].isHidden())
        self.assertEqual(next(detail for key, _name, detail in choice._family_entries["Same as crossing"] if key == "match"),
                         "Plays Beam")

    def test_gallery_tiles_use_local_specimens_while_stage_keeps_full_screens(self):
        import effect_previews
        picture = self.window.glow_style_choice._family_cards["Membrane"][2]
        picture.set_effect("rupture", "rupture", False)
        picture.set_place("edge")
        self.assertTrue(picture.specimen)
        with mock.patch.object(effect_previews, "paint_scene") as paint:
            picture._paint_still(None, picture._still_time(), still=True)
        self.assertIsNotNone(paint.call_args.args[3]["seam"])
        self.assertTrue(paint.call_args.args[3]["pens"])
        shortcut = self.window.switch_style_choice._family_cards["Same as crossing"][2]
        shortcut.set_effect("match", "rupture", True)
        with mock.patch.object(effect_previews.SwitchStill, "_paint_still", autospec=True) as paint_switch:
            shortcut._paint_still(None, .8, still=True)
        paint_switch.assert_called_once_with(shortcut, None, .8, True)
        stage = self.window.effect_preview
        self.assertFalse(stage.specimen)
        stage.set_effect("rupture", "rupture", False)
        stage.set_place("edge")
        painter = mock.Mock(spec=QPainter)
        with mock.patch.object(effect_previews, "paint_scene") as paint:
            stage._paint_still(painter, effects._P_CROSS + .12, still=False)
        painter.fillRect.assert_called_once()
        scene = paint.call_args.args[3]
        self.assertEqual(scene["screens"][1][0], scene["screens"][0][0] + scene["screens"][0][2])
        self.assertEqual(scene["seam"][0], scene["screens"][1][0])
        self.assertEqual(len(scene["screens"]), 2)

    def test_gallery_offscreen_states(self):
        import json
        from pathlib import Path
        from PySide6.QtCore import QCoreApplication, QEvent, QRectF
        from PySide6.QtGui import QColor, QPainter, QPen
        import theme

        output = os.environ.get("BEAMER_DESIGNBUILD_CAPTURE_DIR")
        choice = self.window.glow_style_choice
        page = self.window.stack.currentWidget()
        scroll = page if isinstance(page, QScrollArea) else page.findChild(QScrollArea)
        was_dark = theme.is_dark()
        records = []
        portals = choice._family_entries["Two portals"][0][0]

        def settle():
            for _ in range(6):
                QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                self.app.processEvents()

        with mock.patch("kvm_bridge_win.motion.snapshot", return_value=None), \
             mock.patch("effect_library.on_screen", return_value=False):
            self.window._apply_appearance("light")
            try:
                for state in ("default", "family-selected", "favourite-starred", "small-window"):
                    width, height = (640, 640) if state == "small-window" else (1200, 900)
                    self.window.resize(width, height)
                    choice.set_value("glow" if state == "default" else portals)
                    choice._favourites = {"Two portals"} if state in ("favourite-starred", "small-window") else set()
                    choice._set_category("All")
                    choice.search.clear()
                    self.window._reflect_look()
                    settle()
                    point = choice.category_bar.mapTo(scroll.widget(), QPoint(0, 0))
                    scroll.verticalScrollBar().setValue(max(0, point.y() - 8))
                    settle()
                    choice._stop_gallery()
                    self.assertFalse(choice._gallery_timer.isActive())
                    self.assertTrue(all(picture.playing_since is None
                                        for _card, _star, picture in choice._family_cards.values()))
                    self.assertTrue(self.window.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen))
                    columns = choice._family_layout_key[0]
                    cards = [card for card, _star, _preview in choice._family_cards.values()
                             if not card.isHidden()]
                    # Each type heading starts a new row, so the widest type sets the number of columns.
                    widest = max(sum(not choice._family_cards[family][0].isHidden() for family, _entries in families)
                                 for _title, families in choice._family_sections)
                    # Every row, full or short, starts on the same left-aligned columns.
                    shown_columns = min(columns, widest)
                    lefts = {card.x() for card in cards}
                    self.assertEqual(len(lefts), shown_columns)
                    for index, card in enumerate(cards):
                        self.assertGreater(card.width(), 0)
                        self.assertGreaterEqual(card.x(), 0)
                        self.assertLessEqual(card.geometry().right(), choice.family_area.width())
                        self.assertTrue(all(not card.geometry().intersects(other.geometry())
                                            for other in cards[index + 1:]))
                    rows = {}
                    for card in cards:
                        rows.setdefault(card.y(), []).append(card)
                    for row in rows.values():
                        self.assertLessEqual(len(row), columns)
                        self.assertEqual(min(card.x() for card in row), min(lefts))
                    import tokens
                    # A narrow editor gives the gallery the whole column; a wider editor
                    # places it beside the controls. Check capacity against its own width.
                    self.assertLessEqual(choice.family_area.width(), tokens.PAGE_CONTENT_MAX)
                    limit = max(1, min(7, (choice.family_area.width() + 8) // 108))
                    self.assertLessEqual(columns, limit)
                    self.assertGreaterEqual(columns, max(1, limit // 2))
                    records.append({"state": state, "window": [self.window.width(), self.window.height()],
                                    "page": [page.width(), page.height()], "columns": choice._family_layout_key[0],
                                    "gallery_width": choice.family_area.width(),
                                    "scroll": scroll.verticalScrollBar().value(), "selected": choice.value,
                                    "favourites": sorted(choice._favourites)})
                    if output:
                        directory = Path(output)
                        directory.mkdir(parents=True, exist_ok=True)
                        image = page.grab()
                        painter = QPainter(image)
                        try:
                            painter.setPen(QPen(QColor(theme.colour("signal")), 2))
                            painter.setBrush(Qt.BrushStyle.NoBrush)
                            painter.drawRect(QRectF(0, 0, page.width(), page.height()).adjusted(1, 1, -1, -1))
                        finally:
                            painter.end()
                        self.assertTrue(image.save(str(directory / f"qt-{state}.png")))
                if output:
                    Path(output, "qt-capture.json").write_text(json.dumps({
                        "pid": os.getpid(), "ppid": os.getppid(), "offscreen": True,
                        "platform": os.environ.get("QT_QPA_PLATFORM"), "states": records,
                    }, indent=2) + "\n")
            finally:
                self.window._apply_appearance("dark" if was_dark else "light")

    def test_stage_plays_departure_and_arrival_on_separate_screens(self):
        import effect_previews
        from PySide6.QtGui import QImage, QPainter
        preview = self.window.effect_preview
        preview.set_effect("rupture", "rupture", False)
        preview.place = "edge"
        image = QImage(preview.size(), QImage.Format.Format_ARGB32_Premultiplied)
        painter = QPainter(image)
        try:
            with mock.patch.object(effect_previews, "paint_scene") as paint:
                preview._paint_still(painter, effects._P_CROSS + .12, still=False)
            scene = paint.call_args.args[3]
            self.assertEqual(scene["screens"][1][0], scene["screens"][0][0] + scene["screens"][0][2])
            self.assertEqual(scene["seam"][0], scene["screens"][1][0])
            self.assertEqual(scene["pointer"][2], "windows")
            self.assertGreaterEqual(len(scene["pens"]), 2)
        finally:
            painter.end()
        output = os.environ.get("BEAMER_DESIGNSTICKY_CAPTURE_DIR")
        if output:
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            try:
                preview._paint_still(painter, effects._P_CROSS + .12, still=False)
            finally:
                painter.end()
            self.assertTrue(image.save(os.path.join(output, "qt-playback.png")))

    def test_stage_keeps_each_phase_and_placement_on_the_production_timeline(self):
        import effect_previews
        from PySide6.QtGui import QImage, QPainter
        preview = self.window.effect_preview
        image = QImage(preview.size(), QImage.Format.Format_ARGB32_Premultiplied)
        painter = QPainter(image)
        try:
            for place in ("edge", "corner", "notch", "switch"):
                preview.set_effect("rupture", "rupture", place == "switch")
                preview.place = place if place != "switch" else "edge"
                phases = ((effects._S_START + .12, ["arrive"]),) if place == "switch" else (
                    (effects._P_PUSH + .1, ["depart"]),
                    (effects._P_CROSS + .12, ["depart", "arrive"]))
                # Fit the effect camera before observing the production frame.
                camera = effect_previews._still_view_rect(
                    preview._resolved_switch_effect() if place == "switch" else effects.preview_effect("rupture"),
                    "switch" if place == "switch" else place, preview.effect_size, preview.pace,
                    preview.effect_size_fraction, resting=False)
                for at, roles in phases:
                    with self.subTest(place=place, at=at), \
                            mock.patch.object(effects, "draw", wraps=effects.draw) as draw, \
                            mock.patch.object(effect_previews, "paint_scene") as paint:
                        preview._paint_still(painter, at, still=False)
                        self.assertEqual([call.args[1] for call in draw.call_args_list], roles)
                        scene = paint.call_args.args[3]
                        # A switch crosses nothing, so its scene has no screens.
                        self.assertEqual(len(scene["screens"]), 0 if place == "switch" else 2)
                        stage_camera = paint.call_args.args[2]
                        self.assertEqual(stage_camera.height(), camera.height())
                        self.assertEqual(stage_camera.top(), camera.top())
                        self.assertAlmostEqual(stage_camera.center().x(), camera.center().x())
                        self.assertAlmostEqual(stage_camera.width(), max(
                            camera.width(), preview.width() * camera.height() / preview.height()))
            preview.set_effect("glow", "glow", False)
            preview.place = "notch"
            with mock.patch.object(effect_previews, "paint_scene") as paint:
                preview._paint_still(painter, 1.9, still=True)
            self.assertIsNotNone(paint.call_args.args[3]["notch"])
            self.assertNotIn("seam", paint.call_args.args[3])
        finally:
            painter.end()


@unittest.skipIf(widgets is None, "PySide6 is unavailable")
class SidebarLongNameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_resize_and_page_click_keep_full_name_above_navigation_in_both_palettes(self):
        name = "Primary Production Workstation [LongComputerNameWithoutAnyBreaks123456789]"
        old_dark = widgets.theme.is_dark()
        try:
            for dark in (False, True):
                widgets.theme.set_dark(dark)
                selected = []
                sidebar = widgets.Sidebar([("home", "Home", ""), ("features", "Features", "")], selected.append)
                sidebar.set_window_width(1100)
                sidebar.resize(176, 700)
                sidebar.show()
                sidebar.set_link("signal", "Connected", "PC", response_time_ms=24, connected=True)
                self.app.processEvents()
                short_height = sidebar.link_header.height()
                sidebar.set_link("signal", "Connected", name, response_time_ms=24, connected=True)
                for width in (640, 680, 1100, 680, 640):
                    with self.subTest(width=width, dark=dark):
                        sidebar.set_window_width(width)
                        self.app.processEvents()
                        QTest.mouseClick(sidebar._buttons["features"], Qt.MouseButton.LeftButton)
                        self.app.processEvents()
                        self.hold_width(sidebar)
                        self.assertEqual(selected[-1], "features")
                        self.assertEqual(sidebar.link_peer.accessibleName(), name)
                        if width < 680:
                            self.assertTrue(sidebar.link_peer.isHidden())
                            continue
                        text = sidebar.link_peer.text()
                        self.assertEqual(text.replace("\n", ""), name)
                        self.assertNotIn("…", text)
                        self.assertGreater(sidebar.link_header.height(), short_height)
                        metrics = sidebar.link_peer.fontMetrics()
                        self.assertTrue(all(metrics.horizontalAdvance(line) <= sidebar.link_peer.width()
                                            for line in text.splitlines()))
                        self.assertGreaterEqual(sidebar.link_peer.height(),
                                                metrics.lineSpacing() * len(text.splitlines()) - metrics.leading())
                        self.assertLessEqual(sidebar.link_header.geometry().bottom(), sidebar.link_rule.geometry().top())
                        self.assertLess(sidebar.link_rule.geometry().bottom(),
                                        sidebar._buttons["features"].mapTo(sidebar, QPoint()).y())
                sidebar.close()
                sidebar.deleteLater()
                self.app.processEvents()
        finally:
            widgets.theme.set_dark(old_dark)

    def hold_width(self, sidebar):
        if QApplication.platformName() != "wayland":
            return
        # This sidebar is a top-level test window: mutter's configure for an earlier width can land
        # after setFixedWidth and undo it (in the app the sidebar is laid out inside the window).
        target = sidebar.minimumWidth()
        for _ in range(40):
            if sidebar.width() == target:
                break
            QTest.qWait(25)
            sidebar.resize(target, sidebar.height())
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
