"""Measured row census and repeated disclosure checks with synthetic settings."""

import json
import ast
import os
import time
from pathlib import Path
import sys
import subprocess
import types
from contextlib import ExitStack
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "win_app"))
if os.environ.get("ND1_BASELINE_REF"):
    for name in ("widgets", "feature_ledger", "app_settings", "machines_win", "mobile_page", "audio_page", "kvm_bridge_win"):
        source = subprocess.check_output(["git", "show", f"{os.environ['ND1_BASELINE_REF']}:win_app/{name}.py"],
                                         cwd=ROOT, text=True, encoding="utf-8")
        module = types.ModuleType(name)
        module.__file__ = str(ROOT / "win_app" / f"{name}.py")
        sys.modules[name] = module
        exec(compile(source, module.__file__, "exec"), module.__dict__)

from PySide6.QtCore import QEvent, QEventLoop, QObject, QPoint, QRect, QSignalBlocker, QTimer, Qt
from PySide6.QtGui import QAccessible, QImage, QPainter, QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractButton, QAbstractItemView, QAbstractSpinBox, QBoxLayout, QCheckBox, QComboBox, QLabel, QLineEdit, QPlainTextEdit, QScrollArea, QSlider, QStyle, QStyleOptionComboBox, QTabBar, QWidget

import feature_ledger
import widgets
import theme
import pages_win
import app_settings
import machines_win
import overview_page
from grouped_settings import DisclosureRow, OptionRow
from tools.onerow_qt_inventory import details_in, details_parts, logical_controls
import test_batch02_rows
from test_settings_ledger import mounted_section_owner
import app_config
from core.tests import responder_harness, waiting
from core import i18n
from core.row_descriptions import SETTINGS_ROW_HEIGHT
from shiboken6 import isValid


class GeometryTrace(QObject):
    def __init__(self, controls):
        super().__init__()
        self.values = {control: self.geometry(control) for control in dict.fromkeys(controls)}
        self.changes = []
        for control in self.values:
            control.installEventFilter(self)

    @staticmethod
    def geometry(control):
        return control.geometry().getRect(), control.isHidden()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.Hide):
            current = self.geometry(watched)
            if current != self.values[watched]:
                self.values[watched] = current
                self.changes.append((time.monotonic(), type(watched).__name__, watched.objectName(), current))
        return False

    def snapshot(self, visible_only=False):
        return sorted((type(control).__name__, control.objectName(), self.geometry(control))
                      for control in self.values if isValid(control) and (not visible_only or control.isVisible()))

    def close(self):
        for control in self.values:
            if isValid(control):
                control.removeEventFilter(self)


class LayoutRequests(QObject):
    def __init__(self):
        super().__init__()
        self.count = 0

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.LayoutRequest:
            self.count += 1
        return False


class ND1Rows(test_batch02_rows.Batch02RowGeometryTests):
    # Keep this module's run to its own census and soak, rather than inherited tests.
    test_expandable_rows_stay_attached_at_default_and_narrow_widths = None
    test_expanded_detail_rows_keep_panel_fill_across_pages_and_themes = None
    test_render_settings_pages_light_and_dark_at_wide_and_narrow_sizes = None

    def setUp(self):
        writer = test_batch02_rows.write_synthetic_settings

        def paired_phone(folder):
            path = writer(folder)
            settings = app_config.load_settings(path)
            settings["peers"].append(responder_harness.entry(
                bytes([68]) * 16, "Synthetic phone", platform="ios", port=0,
                token=responder_harness.TOKENS[responder_harness.D]))
            app_config.write_settings(path, settings)
            return path

        with patch.object(test_batch02_rows, "write_synthetic_settings", paired_phone):
            super().setUp()

    def settle(self):
        # A LayoutRequest climbs one container per pass, and the Crossing deck nests deeper than
        # the inherited eight passes reach; drain until two passes in a row deliver none.
        from PySide6.QtCore import QCoreApplication
        requests = LayoutRequests()
        self.app.installEventFilter(requests)
        try:
            quiet = passes = 0
            while passes < 8 or quiet < 2:
                requests.count = 0
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                self.app.processEvents()
                passes += 1
                quiet = quiet + 1 if requests.count == 0 else 0
                self.assertLess(passes, 200, "layout requests did not stop within 200 passes")
        finally:
            self.app.removeEventFilter(requests)

    def settle_disclosures(self):
        # Reference snapshots need finished motion; event drains alone do not advance its clock.
        deadline = time.monotonic() + waiting.HANG_SECONDS
        self.settle()
        while any(getattr(view, "_motion_runs", {}).get("shown")
                  for view in self.window.findChildren(QWidget)):
            self.assertLess(time.monotonic(), deadline,
                            "Disclosure setup motion did not finish")
            QTest.qWait(10)
            self.settle()

    def output(self, name, data):
        destination = os.environ.get("ND1_OUTPUT")
        if destination:
            folder = Path(destination)
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def test_connection_details_clears_its_hover_when_overview_hides(self):
        self.window._select_page('overview')
        self.settle()
        page = self.window.overview_page
        self.assertTrue(page.connection_link.isVisible())
        self.app.sendEvent(page.connection_link, QEvent(QEvent.Type.Enter))
        self.assertTrue(page.connection_link.property('hovered'))
        self.window._select_page('crossing')
        self.settle()
        self.assertFalse(page.connection_link.property('hovered'))

    def test_setting_captions_and_disclosure_gaps_at_desktop_widths(self):
        translations = [i18n.load(language) for language in i18n.LANGUAGES]
        for width in (1280, 1840, 2560):
            self.window.resize(width, 2000 if width == 1840 else 1200)
            for page in self.window._page_indexes:
                self.window._select_page(page)
                self.settle()
                root = self.window.stack.currentWidget()
                for row in root.findChildren(OptionRow):
                    if not row.isVisibleTo(root):
                        continue
                    link = getattr(row, "caption", None)
                    caption = row.title
                    # An Overview setting keeps a static caption with its own link beside or under it.
                    quick = row.objectName().startswith("overview-row-") and link is not None
                    if quick:
                        key = row.objectName().removeprefix("overview-row-")
                        link = self.window.overview_page.links[key]
                        caption = self.window.overview_page.captions[key]
                    title = caption.text()
                    if not title:
                        continue
                    measure = caption.fontMetrics().horizontalAdvance
                    longest = max((catalogue.gettext(title) for catalogue in translations), key=measure)
                    with self.subTest(width=width, page=page, caption=title):
                        try:
                            caption.setText(longest)
                            row.reflow()
                            self.settle()
                            if quick:
                                self.assertLess(caption.height(), 2 * caption.fontMetrics().lineSpacing())
                            if quick or not caption.wordWrap():
                                self.assertGreaterEqual(caption.contentsRect().width() + 1, measure(longest))
                            else:
                                self.assertGreaterEqual(caption.height(), caption.heightForWidth(caption.width()))
                            arrow = row.button if isinstance(row, DisclosureRow) else None
                            end = caption.mapTo(row, QPoint()).x() + measure(longest)
                            if quick:
                                words, arrow = link.findChildren(QLabel)
                                end = words.mapTo(row, QPoint()).x() + words.width()
                            elif arrow is None and link is not None:
                                arrow = link.findChildren(QLabel)[1]
                            if arrow is not None:
                                self.assertLessEqual(abs(arrow.mapTo(row, QPoint()).x() - end), 8)
                        finally:
                            caption.setText(title)
                            row.reflow()

    def test_census(self):
        records, failures = [], []
        render_pages = set(filter(None, os.environ.get("ND1_RENDER_PAGES", "").split(",")))
        for width in (640, 900, 1400):
            self.window.resize(width, 900)
            self.settle()
            for page in pages_win.KEYS:
                if page in ("crossing", "design"):
                    continue
                self.window._select_page(page)
                self.settle()
                root = self.window.stack.currentWidget()
                if os.environ.get("ND1_BASELINE_REF"):
                    for control in root.findChildren(QWidget):
                        if not isinstance(control, (widgets.Switch, QCheckBox, QComboBox, QSlider)) or not control.isVisibleTo(root):
                            continue
                        parent = control.parentWidget()
                        while parent is not None and not isinstance(parent, (
                                widgets.FormRow, app_settings.PropertyRow, feature_ledger._InlineCapabilityRow)):
                            parent = parent.parentWidget()
                        if parent is None:
                            text = getattr(control, "text", lambda: "")()
                            records.append(dict(page=page, width=width, title=control.accessibleName() or text,
                                                kind="native control without a setting row",
                                                row=list(control.geometry().getRect()),
                                                pill=list(control.geometry().getRect())))
                for row in root.findChildren(QWidget):
                    if not row.isVisibleTo(root):
                        continue
                    if isinstance(row, OptionRow):
                        pill, title = row.header, row.title.text()
                        row_kind = "grouped"
                    elif isinstance(row, (widgets.FormRow, app_settings.PropertyRow)):
                        pill, title = getattr(row, "holder", row.control), row.heading.text()
                        row_kind = "property"
                    elif isinstance(row, feature_ledger._InlineCapabilityRow):
                        pill, title = row.control_well, row.accessibleName()
                        row_kind = "disclosure"
                    elif isinstance(row, feature_ledger._FlatCapabilityHeader):
                        pill, title = getattr(row, "state_pill", None), getattr(row, "capability", None)
                        title = title.title if title is not None else row.findChild(QLabel).text()
                        row_kind = "always-open"
                    elif isinstance(row, machines_win.PeerRow):
                        pill, title = getattr(row, "state_pill", None), row.name.text()
                        row_kind = "disclosure"
                    else:
                        continue
                    record = dict(page=page, width=width, title=title, kind=row_kind,
                                  row=[row.x(), row.y(), row.width(), row.height()],
                                  pill=[pill.x(), pill.y(), pill.width(), pill.height()] if pill is not None else None)
                    records.append(record)
                    # Overview rows are the compact variant, with their own authored row height.
                    grouped_floor = overview_page.ROW_HEIGHT if page == "overview" else SETTINGS_ROW_HEIGHT
                    row_floor = ((grouped_floor if row.content_only is None else 0) if row_kind == "grouped" else
                                 54 if row_kind == "always-open" else
                                 120 if row_kind == "disclosure" else
                                 24 if isinstance(row, widgets.FormRow) else 30)
                    minimum_height = max(row_floor, row.minimumHeight(), row.minimumSizeHint().height())
                    if row.height() < minimum_height or (row_kind == "property" and pill is None):
                        failures.append(record)
                    if pill is not None and not pill.isHidden():
                        minimum = pill.minimumSizeHint().expandedTo(pill.minimumSize())
                        if pill.width() < max(1, minimum.width()) or pill.height() < max(1, minimum.height()):
                            failures.append(dict(record, compressed_pill=[minimum.width(), minimum.height()]))
                        pill_in_row = pill.mapTo(row, QPoint())
                        if not row.rect().contains(QRect(pill_in_row, pill.size())):
                            failures.append(dict(page=page, width=width, title=title,
                                                 clipped_pill=[pill_in_row.x(), pill_in_row.y(),
                                                               pill.width(), pill.height()]))
                        pill_in_page = pill.mapTo(root, QPoint())
                        if pill_in_page.x() < 0 or pill_in_page.x() + pill.width() > root.width():
                            failures.append(dict(page=page, width=width, title=title,
                                                 overflow="pill exceeds page width"))
                    control = getattr(row, "control", None)
                    if control is not None and pill is not None and pill.isAncestorOf(control):
                        minimum = control.minimumSizeHint().expandedTo(control.minimumSize())
                        if isinstance(control, QComboBox):
                            # Qt's unconstrained menu hint can exceed the authored caption cap.
                            minimum = minimum.boundedTo(control.maximumSize())
                            option = QStyleOptionComboBox()
                            control.initStyleOption(option)
                            field = control.style().subControlRect(
                                QStyle.ComplexControl.CC_ComboBox, option,
                                QStyle.SubControl.SC_ComboBoxEditField, control)
                            self.assertTrue(field.isValid() and control.rect().contains(field), record)
                            self.assertEqual(option.currentText, control.currentText(), record)
                            caption = control.fontMetrics().elidedText(
                                option.currentText, Qt.TextElideMode.ElideRight, field.width())
                            if option.currentText:
                                self.assertTrue(caption.strip() and caption != "…", record)
                                self.assertGreaterEqual(field.height(), control.fontMetrics().height(), record)
                            accessible = QAccessible.queryAccessibleInterface(control)
                            self.assertIsNotNone(accessible, record)
                            self.assertEqual(accessible.text(QAccessible.Text.Value), control.currentText(), record)
                            record["native_caption"] = caption
                            record["accessible_value"] = accessible.text(QAccessible.Text.Value)
                        if control.width() < max(1, minimum.width()) or control.height() < max(1, minimum.height()):
                            failures.append(dict(record, compressed_control=[minimum.width(), minimum.height()]))
                        rect = control.rect()
                        rect.moveTopLeft(control.mapTo(pill, QPoint(0, 0)))
                        if not pill.rect().contains(rect):
                            failures.append(dict(page=page, width=width, title=title,
                                                 clipped_control=[rect.x(), rect.y(), rect.width(), rect.height()]))
                    origin = row.mapTo(root, QPoint(0, 0))
                    if origin.x() < 0 or origin.x() + row.width() > root.width():
                        failures.append(dict(page=page, width=width, title=title, overflow="page right edge"))
                scrolls = [root] if isinstance(root, QScrollArea) else root.findChildren(QScrollArea)
                for scroll in scrolls:
                    bar = scroll.verticalScrollBar()
                    if bar.isVisible() and bar.maximum() == 0:
                        failures.append(dict(page=page, width=width, scrollbar="idle track"))
                render = os.environ.get("ND1_RENDER")
                if render and width in (640, 900) and (not render_pages or page in render_pages):
                    for appearance in ("light", "dark"):
                        self.window._apply_appearance(appearance)
                        self.settle()
                        destination = Path(render)
                        destination.mkdir(parents=True, exist_ok=True)
                        document = root.widget() if isinstance(root, QScrollArea) else root
                        pixels = document.grab()
                        image = QImage(pixels.size(), QImage.Format.Format_ARGB32)
                        image.fill(QColor(theme.colour("ground")))
                        painter = QPainter(image)
                        painter.drawPixmap(0, 0, pixels)
                        painter.end()
                        self.assertTrue(image.save(str(destination / f"qt-{page}-{width}-{appearance}.png")))
        self.output("qt-census.json", dict(records=records, failures=failures))
        self.assertTrue(records)
        if not os.environ.get("ND1_BASELINE"):
            self.assertEqual(failures, [], f"{len(failures)} row failures: {failures[:4]}")

    def test_disclosure_soak(self):
        duration = float(os.environ.get("ND1_SOAK_SECONDS", "0"))
        started = time.monotonic()
        deadline = started + duration
        cycles, coverage, coverage_by_width = 0, {}, {}
        path = Path(self.folder.name) / "settings.json"
        before = path.read_bytes()
        while True:
            self.window.resize((640, 900, 1400)[cycles % 3], 900)
            self.settle_disclosures()
            for page in pages_win.KEYS:
                ledger = self.window._page_ledgers.get(page)
                self.window._select_page(page)
                if hasattr(ledger, "set_visible_keys"):
                    ledger.set_visible_keys(None)
                self.settle_disclosures()
                names = []
                for item, capability in getattr(ledger, "_records", ()):
                    if not hasattr(ledger, "register"):
                        original = capability.controls
                        self.assertIsNotNone(original.parentWidget(), (page, capability.key))
                        shown = capability.state()
                        if original.isVisibleTo(self.window.stack.currentWidget()):
                            names.append(capability.key)
                        self.assertTrue(mounted_section_owner(ledger, capability).isAncestorOf(original),
                                        (page, capability.key))
                        self.assertIs(capability.controls, original, (page, capability.key))
                        self.assertEqual(capability.state(), shown, (page, capability.key))
                        self.assertEqual(path.read_bytes(), before, (page, capability.key))
                        continue
                    if item is None:
                        self.assertIsNotNone(capability.controls.parentWidget(), (page, capability.key))
                        if capability.controls.isVisibleTo(self.window.stack.currentWidget()):
                            names.append(capability.key)
                        continue
                    if item.isHidden():
                        continue
                    names.append(capability.key)
                    shown = capability.state()
                    original = ledger.register.itemWidget(item, 0)
                    detail = item.data(0, Qt.ItemDataRole.UserRole + 3)
                    if not ledger.always_open and detail is not None:
                        ledger.register.scrollToItem(item)
                        self.settle_disclosures()
                        for _ in range(20 if cycles == 0 else 2):
                            rect = ledger.register.visualItemRect(item)
                            was_open = item.isExpanded()
                            QTest.mouseClick(ledger.register.viewport(), Qt.MouseButton.LeftButton,
                                             pos=QPoint(rect.left() + 20, rect.center().y()))
                            self.settle_disclosures()
                            self.assertNotEqual(item.isExpanded(), was_open, (page, capability.key))
                            if item.isExpanded():
                                header = ledger.register.visualItemRect(item)
                                body = ledger.register.visualItemRect(detail)
                                self.assertEqual(header.left(), body.left(), (page, capability.key))
                                self.assertEqual(header.right(), body.right(), (page, capability.key))
                                self.assertEqual(header.bottom() + 1, body.top(), (page, capability.key))
                                self.assertGreater(body.height(), 0, (page, capability.key))
                            self.assertEqual(capability.state(), shown, (page, capability.key))
                            self.assertEqual(path.read_bytes(), before, (page, capability.key))
                    self.assertIs(ledger.register.itemWidget(item, 0), original, (page, capability.key))
                    self.assertEqual(capability.state(), shown, (page, capability.key))
                    self.assertEqual(path.read_bytes(), before, (page, capability.key))
                coverage[page] = names
                root = self.window.stack.currentWidget()
                shown_values = self.exercise_visible_folds(page, root, ledger, coverage, path, before, cycles)
                if page == "crossing":
                    shown_values = {control: value for control, value in shown_values.items()
                                    if control.isVisibleTo(root)}
                    QTest.mouseClick(self.window.crossing_extra_button, Qt.MouseButton.LeftButton)
                    self.settle_disclosures()
                    self.assertTrue(ledger.showing_extras)
                    self.assertTrue(ledger.extras.isVisibleTo(root))
                    self.assertFalse(ledger.main.isVisibleTo(root))
                    coverage[page].append("navigation:Additional features")
                    extras = [capability.key for _, capability in ledger._records
                              if capability.controls.isVisibleTo(ledger.extras)]
                    self.assertTrue(extras)
                    coverage[page].extend("extra:" + key for key in extras)
                    self.exercise_visible_folds(page, root, ledger, coverage, path, before, cycles)
                    QTest.mouseClick(ledger.back_button, Qt.MouseButton.LeftButton)
                    self.settle_disclosures()
                    self.assertFalse(ledger.showing_extras)
                    self.assertTrue(ledger.main.isVisibleTo(root))
                    self.assertEqual(path.read_bytes(), before)
                    for control, value in shown_values.items():
                        self.assertEqual(self.value_of(control), value,
                                         (page, control.accessibleName(), "navigation changed value"))
                    coverage[page].append("navigation:Back to controls")
                    coverage[page].append("edit-mode:Arrange screens")
            cycles += 1
            coverage_by_width[str(self.window.width())] = dict(coverage)
            self.output("qt-soak.json", dict(cycles=cycles, coverage=coverage,
                                            coverage_by_width=coverage_by_width,
                                            seconds=time.monotonic() - started, failures=[]))
            if time.monotonic() >= deadline and cycles >= 3:
                break
            time.sleep(.1)

    def assert_natural_disclosure_geometry(self, row, header, body, page, name):
        from grouped_settings import DisclosureRow
        grouped = getattr(row, "grouped_row", row)
        if isinstance(grouped, DisclosureRow):
            head = QRect(grouped.header.mapTo(row, QPoint()), grouped.header.size())
            detail = QRect(body.mapTo(row, QPoint()), body.size())
            well = QRect(grouped.well.mapTo(row, QPoint()), grouped.well.size())
            self.assertGreater(header.width(), 0, (page, name))
            self.assertLess(header.width(), grouped.width() / 2, (page, name, "right chevron"))
            self.assertTrue(row.rect().contains(head), (page, name, "header inside group"))
            self.assertTrue(row.rect().contains(well), (page, name, "well inside group"))
            self.assertTrue(well.contains(detail), (page, name, "body inside well"))
            contents = [getattr(row, "content", None),
                        *(entry.content_only for entry in grouped.well.rows)]
            for content in dict.fromkeys(view for view in contents if view is not None):
                content_box = QRect(content.mapTo(row, QPoint()), content.size())
                self.assertTrue(well.contains(content_box), (page, name, "native content inside well"))
                self.assertTrue(content.isVisibleTo(grouped.well), (page, name, "native content visible"))
            self.assertEqual(head.bottom() + 1, well.top(), (page, name, "well below header"))
            return head, detail
        layout = row.layout()
        self.assertIsNotNone(layout, (page, name, "disclosure layout"))
        margins = layout.contentsMargins()
        available = (row.contentsRect().width() - margins.left() - margins.right())
        self.assertGreater(available, 0, (page, name, "disclosure content width"))
        head = header.rect()
        head.moveTopLeft(header.mapTo(row, QPoint()))
        detail = body.rect()
        detail.moveTopLeft(body.mapTo(row, QPoint()))
        self.assertGreater(head.width(), 0, (page, name, "natural disclosure width"))
        self.assertEqual(head.width(), min(header.sizeHint().width(), available),
                         (page, name, "natural disclosure width"))
        self.assertEqual(head.left(), detail.left(), (page, name, "body left"))
        self.assertEqual(detail.width(), available, (page, name, "body fills group"))
        self.assertLessEqual(head.right(), detail.right(), (page, name, "header within body width"))
        self.assertEqual(head.bottom() + 1, detail.top(), (page, name, "gap"))
        self.assertTrue(row.rect().contains(head), (page, name, "header inside group"))
        self.assertTrue(row.rect().contains(detail), (page, name, "body inside group"))
        return head, detail

    def exercise_visible_folds(self, page, root, ledger, coverage, path, before, cycles, pill_geometry=None,
                               burst_records=None):
        custom = getattr(ledger, "custom_disclosures", ())
        def all_folds():
            folds = []
            for fold in details_in(root):
                button, content = details_parts(fold)
                grouped = getattr(fold, "grouped_row", fold)
                if isinstance(grouped, DisclosureRow):
                    content = grouped.well
                folds.append((fold, button, content))
            known = {button for _, button, _ in folds}
            for fold in root.findChildren(DisclosureRow):
                if fold.button not in known:
                    folds.append((fold, fold.button, fold.well))
                    known.add(fold.button)
            return folds + [entry for entry in custom if entry[1] not in known]
        initial_values = self.setting_values(root, {button for _, button, _ in all_folds()})
        visited = set()
        recorded_pills = set()

        def collect_passive_pills(scope):
            if pill_geometry is None:
                return
            for row in scope.findChildren(OptionRow):
                if row in recorded_pills or row.control is None or not row.isVisibleTo(root):
                    continue
                recorded_pills.add(row)
                pill, control = row.header, row.control
                self.assertIs(control.parentWidget(), pill, (page, row.title.text()))
                # Inline compound controls can carry their names instead of using a row title.
                named = row.title.text() or control.accessibleName()
                if not named:
                    focusable = [inner for inner in control.findChildren(QWidget)
                                 if inner.focusPolicy() != Qt.FocusPolicy.NoFocus and inner.isVisibleTo(control)]
                    names = [inner.accessibleName() or (inner.text() if isinstance(inner, QAbstractButton) else "")
                             for inner in focusable]
                    named = " ".join(names) if focusable and all(name.strip() for name in names) else ""
                self.assertTrue(named.strip(), (page, type(control).__name__, "state pill has no title"))
                self.assertTrue(control.isVisibleTo(root), (page, row.title.text()))
                head = QRect(row.header.mapTo(row, QPoint()), row.header.size())
                well = QRect(pill.mapTo(row, QPoint()), pill.size())
                native = QRect(control.mapTo(pill, QPoint()), control.size())
                minimum = overview_page.ROW_HEIGHT if page == "overview" else SETTINGS_ROW_HEIGHT
                if page == "design" and ledger.preview.isAncestorOf(row):
                    minimum = 42
                # A row whose note sits under its title line in the same card (App's Language) reaches
                # the row height as a whole card; its header is only the title line.
                noted = any(note.isVisibleTo(row) for note in getattr(row, "notes", ()))
                self.assertGreaterEqual(row.height() if noted else row.header.height(), minimum,
                                        (page, row.title.text(), "noted" if noted else "header"))
                self.assertTrue(row.rect().contains(head), (page, row.title.text(), head))
                self.assertTrue(head.contains(well), (page, row.title.text(), well))
                self.assertTrue(pill.rect().contains(native), (page, row.title.text(), native))
                self.assertGreater(native.width(), 0)
                self.assertGreater(native.height(), 0)
                self.assertEqual(path.read_bytes(), before, (page, "state pill changed settings"))
                pill_geometry.append(dict(width=self.window.width(), page=page,
                    title=row.title.text(), kind="OptionRow", header=list(head.getRect()),
                    body=list(well.getRect()), native=list(native.getRect()),
                    value=self.value_of(control), passive=True))
            for pill in scope.findChildren(widgets.SettingValuePill):
                if pill in recorded_pills or pill.summary is None or not pill.isVisibleTo(root):
                    continue
                recorded_pills.add(pill)
                row = pill.parentWidget()
                while row is not None and not isinstance(row, (
                        widgets.FormRow, app_settings.PropertyRow, feature_ledger._InlineCapabilityRow)):
                    row = row.parentWidget()
                self.assertIsNotNone(row, (page, "passive well has no title band"))
                header = row._header if isinstance(row, widgets.FormRow) else row.header
                body = pill.details
                self.assertIsInstance(pill.summary, QLabel)
                self.assertTrue(pill.summary.text().strip(), (page, pill.control.accessibleName()))
                self.assertEqual(pill.size().toTuple(), (264, 48))
                self.assertGreaterEqual(header.height(), 24 if isinstance(row, widgets.FormRow) else
                                        30 if isinstance(row, app_settings.PropertyRow) else SETTINGS_ROW_HEIGHT)
                self.assertTrue(body.isVisibleTo(root))
                self.assertTrue(pill.control.isVisibleTo(body))
                head = QRect(header.mapTo(row, QPoint()), header.size())
                detail = QRect(body.mapTo(row, QPoint()), body.size())
                self.assertEqual(head.left(), detail.left(), (page, "body left"))
                self.assertEqual(head.right(), detail.right(), (page, "body right"))
                self.assertGreaterEqual(detail.top(), head.bottom() + 1, (page, "body below title"))
                self.assertTrue(row.rect().contains(detail), (page, "body inside row", detail))
                self.assertTrue(row.rect().contains(QRect(pill.mapTo(row, QPoint()), pill.size())),
                                (page, "well inside row"))
                native = QRect(pill.control.mapTo(body, QPoint()), pill.control.size())
                self.assertTrue(body.rect().contains(native), (page, "complete native editor", native))
                control = pill.control
                expected = pill._value() if pill._value else None
                if expected is None:
                    if isinstance(control, QComboBox):
                        expected = control.currentText()
                    elif isinstance(control, (QSlider, QAbstractSpinBox)):
                        expected = str(control.value())
                    elif isinstance(control, QLabel):
                        expected = control.text()
                    elif isinstance(control, widgets.InputRecorder):
                        expected = control.title
                    else:
                        expected = ", ".join(button.text() for button in control.findChildren(QAbstractButton)
                                             if button.isChecked()) or control.accessibleName()
                if isinstance(control, QComboBox) and pill.summary.text() != str(expected):
                    self.assertEqual(pill.summary.toolTip(), str(expected))
                    self.assertEqual(pill.summary.accessibleDescription(), str(expected))
                    self.assertIn(pill.summary.text(), (widgets.tr("Selected"), widgets.tr("Choose")))
                else:
                    self.assertEqual(pill.summary.text(), str(expected), (page, "current native value"))
                self.assertEqual(path.read_bytes(), before, (page, "passive geometry changed settings"))
                pill_geometry.append(dict(width=self.window.width(), page=page,
                                          title=pill.control.accessibleName(), kind=type(row).__name__,
                                          header=list(head.getRect()), body=list(detail.getRect()),
                                          native=list(native.getRect()), summary=pill.summary.text(), passive=True))

        def visit(scope):
            collect_passive_pills(scope)
            while True:
                candidates = [entry for entry in all_folds() if entry[1] not in visited
                              and entry[1].isVisibleTo(root)
                              and (scope is root or scope.isAncestorOf(entry[1]))]
                if not candidates:
                    return
                fold, button, body = candidates[0]
                visited.add(button)
                name = button.accessibleName() or button.text()
                values = self.setting_values(root, {toggle for _, toggle, _ in all_folds()})
                names = {control: (type(control).__name__, control.accessibleName(), control.objectName())
                         for control in values}
                rich = pill_geometry is not None and isinstance(fold, widgets.SettingValuePill)
                row, header = fold, button
                if rich:
                    row = fold.parentWidget()
                    while row is not None and not isinstance(row, (
                            widgets.FormRow, app_settings.PropertyRow, feature_ledger._InlineCapabilityRow)):
                        row = row.parentWidget()
                    self.assertIsNotNone(row, (page, name, "rich pill has no title band"))
                    header = row._header if isinstance(row, widgets.FormRow) else row.header
                attached = (bool(fold.property("ledger_control_group"))
                            or isinstance(fold, DisclosureRow) or (fold, button, body) in custom)
                following = self.flow_after(row, root) if attached or rich else None
                following_owner = row
                if following is not None:
                    while following_owner.parentWidget() is not following.parentWidget():
                        following_owner = following_owner.parentWidget()
                        self.assertIsNotNone(following_owner, (page, name, "following ownership"))
                following_position = (lambda: following.mapTo(root, QPoint()).y()) if following is not None else None
                displacement = "following widget"
                def following_context():
                    parent = following.parentWidget()
                    return dict(width=self.window.width(), owner=following_owner.geometry().getRect(),
                                following=following.geometry().getRect(), parent=parent.mapTo(root, QPoint()).y(),
                                scroll=root.verticalScrollBar().value() if isinstance(root, QScrollArea) else None)

                if rich and isinstance(row, feature_ledger._InlineCapabilityRow):
                    item = next(item for item, entry in ledger._inline_controls.items() if entry[0] is row)
                    next_item = ledger.register.itemBelow(item)
                    if next_item is not None:
                        following_position = lambda: ledger.register.visualItemRect(next_item).top()
                        displacement = "following tree item"
                    else:
                        following_position = lambda: ledger.register.height()
                        displacement = "last tree item content extent"
                nested_visited = False
                initial_checked = button.isChecked()
                repetitions = (2 if burst_records is not None else
                               (20 if rich else 2) if pill_geometry is not None else (20 if cycles < 3 else 2))
                recorded = False
                for _ in range(repetitions):
                    was_open = button.isChecked()
                    old_height = row.height()
                    old_y = following_position() if following_position is not None else None
                    old_following_height = following_owner.height()
                    old_body_height = body.height()
                    before_position = following_context() if following is not None else None
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                    self.settle_disclosures()
                    self.assertNotEqual(button.isChecked(), was_open, (page, name))
                    self.assertEqual(not body.isHidden(), button.isChecked(), (page, name))
                    if attached or rich:
                        delta = -old_body_height if was_open else body.height()
                        self.assertEqual(row.height() - old_height, delta, (page, name, "group push"))
                        if following_position is not None:
                            # An ancestor's next section follows that ancestor's delta, not the inner row's.
                            following_delta = (following_owner.height() - old_following_height
                                               if following is not None and displacement == "following widget"
                                               else delta)
                            actual = following_position() - old_y
                            if actual != following_delta:
                                after_position = following_context() if following is not None else None
                                self.assertEqual(actual, following_delta,
                                                 (page, name, "following push", before_position, after_position))
                        if button.isChecked():
                            head = header.rect()
                            head.moveTopLeft(header.mapTo(row, QPoint()))
                            detail = body.rect()
                            detail.moveTopLeft(body.mapTo(row, QPoint()))
                            if attached and not rich:
                                self.assert_natural_disclosure_geometry(row, header, body, page, name)
                            else:
                                self.assertEqual(head.left(), detail.left(), (page, name))
                                self.assertEqual(head.right(), detail.right(), (page, name))
                                self.assertEqual(head.bottom() + 1, detail.top(), (page, name, "gap"))
                            self.assertGreater(body.height(), 0, (page, name))
                            if pill_geometry is not None and not recorded:
                                pill_geometry.append(dict(width=self.window.width(), page=page, title=name,
                                                          kind=type(getattr(row, "grouped_row", row)).__name__, header=list(head.getRect()),
                                                          body=list(detail.getRect()), row_push=delta,
                                                          following_push=(following_position() - old_y
                                                                          if following_position is not None else None),
                                                          following_owner=type(following_owner).__name__,
                                                          displacement=displacement))
                                recorded = True
                    if button.isChecked() and not nested_visited:
                        self.assertTrue(logical_controls(body) or isinstance(body, QLabel) and body.text().strip()
                                        or any(label.text().strip() for label in body.findChildren(QLabel)),
                                        (page, name, "empty"))
                        visit(body)
                        nested_visited = True
                    if burst_records is not None:
                        target = fold
                        if isinstance(fold, widgets.SettingValuePill):
                            target = fold.parentWidget()
                            while target is not None and not isinstance(target, (
                                    widgets.FormRow, app_settings.PropertyRow, feature_ledger._InlineCapabilityRow)):
                                target = target.parentWidget()
                            self.assertIsNotNone(target, (page, name))
                        document = root.widget() if isinstance(root, QScrollArea) else root
                        snapshot = lambda: (target.geometry().getRect(),
                                            body.geometry().getRect() if not body.isHidden() else None,
                                            document.height())
                        observed = [target, body, document, *target.findChildren(QWidget), *body.findChildren(QWidget)]
                        successor = self.flow_after(target, root)
                        if successor is not None:
                            observed.append(successor)
                        fit_targets = []
                        fitter = (getattr(getattr(ledger, "scroll", None), "column_fit", None)
                                  or getattr(root, "column_fit", None))
                        if fitter is not None:
                            fit_targets.append((fitter, "_fit_impl"))
                        if hasattr(ledger, "_fit_document"):
                            fit_targets.append((ledger, "_fit_document"))
                        elapsed = self.rapid_clicks(
                            lambda: QTest.mousePress(button, Qt.MouseButton.LeftButton, delay=0),
                            lambda: QTest.mouseRelease(button, Qt.MouseButton.LeftButton, delay=0),
                            lambda: (button.isChecked(), not body.isHidden()), snapshot, (page, name), observed, fit_targets)
                        burst_records.append(dict(width=self.window.width(), page=page, title=name,
                                                  kind=type(target).__name__, opened=button.isChecked(),
                                                  clicks=20, **elapsed))
                    self.assertEqual(path.read_bytes(), before, (page, name))
                    for control, value in values.items():
                        try:
                            actual = self.value_of(control)
                        except RuntimeError:
                            self.fail((page, name, names[control], "control replaced"))
                        self.assertEqual(actual, value, (page, name, names[control], "shown value changed"))
                self.assertEqual(button.isChecked(), initial_checked, (page, name, "final disclosure state"))
                coverage[page].append("fold:" + name)
                coverage[page].extend("control:" + (control.accessibleName() or
                                      getattr(control, "text", lambda: "")() or type(control).__name__)
                                      for control in values if control.isVisibleTo(root))
        visit(root)
        for row in root.findChildren(QWidget):
            if isinstance(row, (widgets.FormRow, app_settings.PropertyRow,
                                feature_ledger._InlineCapabilityRow, machines_win.PeerRow)):
                if row.isVisibleTo(root):
                    title = (row.name.text() if isinstance(row, machines_win.PeerRow) else
                             row.heading.text() if hasattr(row, "heading") else row.accessibleName())
                    coverage[page].append("value:" + title)
        return initial_values

    # A timed burst starts only after the observed views have been still, and the event loop
    # prompt, for this long. Qt timer lag is the real signal that the host is descheduling the
    # GUI thread; a blind sleep would neither detect nor wait out that load.
    BURST_SETTLE_SECONDS = .250
    BURST_SETTLE_DEADLINE = 3.0
    BURST_LOOP_LAG_SECONDS = .020
    # Timing gates measure wall time, so a load stall on a shared host can miss them while the
    # GUI thread spends a few milliseconds of CPU (L99: 302 ms handler, 11 ms thread time).
    # The settle gate subtracts measured host stalls (host_stall_ms); any timing-only miss is
    # also re-measured. State and geometry failures are never retried.
    BURST_TIMING_ATTEMPTS = 3

    def burst_settle_gate(self, trace):
        loop = QEventLoop()
        wake = QTimer()
        wake.setSingleShot(True)
        wake.setTimerType(Qt.TimerType.PreciseTimer)
        wake.timeout.connect(loop.quit)
        started = calm_since = time.monotonic()
        worst_lag = 0.
        while True:
            asked = time.monotonic()
            wake.start(10)
            loop.exec()
            self.app.processEvents()
            now = time.monotonic()
            lag = max(0., now - asked - .010)
            worst_lag = max(worst_lag, lag)
            moved = max((entry[0] for entry in trace.changes), default=0.)
            if lag > self.BURST_LOOP_LAG_SECONDS or moved > calm_since:
                calm_since = now
            calm = now - calm_since >= self.BURST_SETTLE_SECONDS
            if calm or now - started >= self.BURST_SETTLE_DEADLINE:
                return dict(settle_gate_ms=round((now - started) * 1000, 1), settle_gate_calm=calm,
                            settle_gate_worst_lag_ms=round(worst_lag * 1000, 1))

    @staticmethod
    def host_stall_ms(ticks, fits, until):
        # A gap between probe ticks beyond its 5 ms period, less the GUI thread's own CPU time
        # and any measured fit in that gap, is time the host did not run the thread. Gaps within
        # 4 ms of the period are jitter. Counting fits in full keeps a slow fit (even one that
        # sleeps) charged to the app, never excused as a stall.
        stall = 0.
        for (start, cpu_start), (end, cpu_end) in zip(ticks, ticks[1:]):
            if start >= until:
                break
            end_clipped = min(end, until)
            fitted = sum(max(0., min(fit_end, end_clipped) - max(fit_start, start))
                         for _, fit_start, fit_end in fits)
            excess = (end_clipped - start) - .005 - (cpu_end - cpu_start) - fitted - .004
            stall += max(0., excess)
        return stall * 1000

    def rapid_clicks(self, press, release, state, snapshot, context, observed, fit_targets):
        attempts = []
        for attempt in range(1, self.BURST_TIMING_ATTEMPTS + 1):
            result, check_timing = self.rapid_clicks_once(
                press, release, state, snapshot, context, observed, fit_targets)
            attempts.append({key: result[key] for key in (
                "settled_ms", "host_stall_ms", "max_handler_ms", "max_handler_thread_ms", "settle_gate_ms", "settle_gate_calm")})
            result.update(attempt=attempt, attempts=attempts)
            try:
                check_timing(result)
                return result
            except AssertionError:
                if attempt == self.BURST_TIMING_ATTEMPTS:
                    raise

    def rapid_clicks_once(self, press, release, state, snapshot, context, observed, fit_targets):
        trace = GeometryTrace(observed)
        gate = self.burst_settle_gate(trace)
        initial_controls = dict(trace.values)
        # Qt can retain stale child rectangles while hidden; time their reflow, then require
        # the complete final snapshot to remain stable rather than restore that stale cache.
        expected_state, expected_geometry = state(), (snapshot(), trace.snapshot(visible_only=True))
        fits, handlers, handler_threads = [], [], []
        input_intervals, fit_intervals = [], []
        active_input = (None, "setup")
        def measured_input(action, index, phase):
            nonlocal active_input
            active_input = (index, phase)
            started, cpu_started = time.monotonic(), time.thread_time()
            try:
                return action()
            finally:
                ended, cpu_ended = time.monotonic(), time.thread_time()
                input_intervals.append(dict(
                    index=index, phase=phase,
                    start_ms=(started - input_started) * 1000, end_ms=(ended - input_started) * 1000,
                    duration_ms=(ended - started) * 1000,
                    thread_start_ms=(cpu_started - input_cpu_started) * 1000,
                    thread_end_ms=(cpu_ended - input_cpu_started) * 1000,
                    thread_ms=(cpu_ended - cpu_started) * 1000))
                active_input = (index, "settling")
        def measured_fit(original, name):
            def run(*args, **kwargs):
                started, cpu_started = time.monotonic(), time.thread_time()
                index, phase = active_input
                try:
                    return original(*args, **kwargs)
                finally:
                    ended, cpu_ended = time.monotonic(), time.thread_time()
                    fits.append((name, started, ended))
                    fit_intervals.append(dict(
                        name=name, index=index, phase=phase,
                        start_ms=(started - input_started) * 1000, end_ms=(ended - input_started) * 1000,
                        duration_ms=(ended - started) * 1000,
                        thread_start_ms=(cpu_started - input_cpu_started) * 1000,
                        thread_end_ms=(cpu_ended - input_cpu_started) * 1000,
                        thread_ms=(cpu_ended - cpu_started) * 1000))
            return run
        try:
            with ExitStack() as patches:
                for owner, name in fit_targets:
                    patches.enter_context(patch.object(owner, name, measured_fit(getattr(owner, name), name)))
                input_started = time.monotonic()
                input_cpu_started = time.thread_time()
                for index in range(1, 20):
                    started, cpu_started = time.monotonic(), time.thread_time()
                    measured_input(press, index, "press")
                    measured_input(release, index, "release")
                    handlers.append(time.monotonic() - started)
                    handler_threads.append(time.thread_time() - cpu_started)
                t0, cpu_started = time.monotonic(), time.thread_time()
                measured_input(press, 20, "press")
                measured_input(release, 20, "release")
                handler_end = time.monotonic()
                handlers.append(handler_end - t0)
                handler_threads.append(time.thread_time() - cpu_started)
                # A 5 ms probe tick records when the GUI thread could next run, so the settle
                # gate can tell host descheduling apart from the thread's own work and fits.
                ticks = [(handler_end, time.thread_time())]
                probe = QTimer()
                probe.setTimerType(Qt.TimerType.PreciseTimer)
                probe.timeout.connect(lambda: ticks.append((time.monotonic(), time.thread_time())))
                probe.start(5)
                self.app.processEvents()
                first_drain_end = time.monotonic()
                loop = QEventLoop()
                wake = QTimer()
                wake.setSingleShot(True)
                wake.setTimerType(Qt.TimerType.PreciseTimer)
                wake.timeout.connect(loop.quit)
                while True:
                    now = time.monotonic()
                    last_change = max((entry[0] for entry in trace.changes), default=t0)
                    fit_end = max((entry[2] for entry in fits), default=t0)
                    relevant_end = max(t0, last_change, fit_end, handler_end)
                    target = min(t0 + 1, max(t0 + .350, relevant_end + .100))
                    if now >= target:
                        break
                    wake.start(max(1, int((target - now) * 1000) + 1))
                    loop.exec()
                    self.app.processEvents()
                stable_geometry = trace.snapshot()
                wake.start(100)
                loop.exec()
                self.app.processEvents()
                probe.stop()
                now = time.monotonic()
                last_change = max((entry[0] for entry in trace.changes), default=t0)
                fit_end = max((entry[2] for entry in fits), default=t0)
                relevant_end = max(t0, last_change, fit_end, handler_end)
                final = (snapshot(), trace.snapshot(visible_only=True))
                relevant_fits = [entry for entry in fits if entry[2] >= t0]
                settled_ms = max(0, (relevant_end - t0) * 1000)
                stall_ms = self.host_stall_ms(ticks, fits, relevant_end)
                result = dict(settled_ms=settled_ms, host_stall_ms=stall_ms,
                              settled_less_stall_ms=settled_ms - stall_ms, input_ms=(t0 - input_started) * 1000,
                              handler_ms=(handler_end - t0) * 1000, max_handler_ms=max(handlers) * 1000,
                              max_handler_thread_ms=max(handler_threads) * 1000,
                              last_geometry_ms=max(0, (last_change - t0) * 1000),
                              first_drain_ms=(first_drain_end - t0) * 1000,
                              observation_ms=(now - t0) * 1000,
                              geometry_changes=sum(entry[0] >= t0 for entry in trace.changes),
                              fits=[dict(name=name, start_ms=(start - t0) * 1000,
                                         end_ms=(end - t0) * 1000, duration_ms=(end - start) * 1000)
                                    for name, start, end in relevant_fits])
                result.update(gate)
                result.update(input_intervals=input_intervals, all_fits=fit_intervals,
                              # Which widgets moved last, so a settle overrun names its cause.
                              last_changes=[dict(ms=round((entry[0] - t0) * 1000, 1), kind=entry[1], name=entry[2],
                                                 geometry=entry[3][0], hidden=entry[3][1])
                                            for entry in trace.changes if entry[0] >= t0][-12:])
                self.output("qt-latest-burst-timing.json", dict(context=context, **result))
                if final != expected_geometry:
                    self.output("qt-burst-geometry-difference.json", [
                        dict(kind=type(control).__name__, name=control.objectName(),
                             text=control.text() if isinstance(control, (QLabel, QAbstractButton)) else "",
                             visible=control.isVisible(), before=value, after=trace.geometry(control))
                        for control, value in initial_controls.items()
                        if isValid(control) and trace.geometry(control) != value])
                self.assertEqual(state(), expected_state, (*context, "burst final state", result))
                self.assertEqual(final, expected_geometry, (*context, "burst final geometry", result))
                self.assertEqual(trace.snapshot(), stable_geometry, (*context, "full final geometry unstable", result))
                quiet_after = now - relevant_end
                def check_timing(result):
                    self.assertGreaterEqual(quiet_after, .100, (*context, "unstable geometry", result))
                    self.assertLessEqual(result["max_handler_ms"], 250, (*context, "handler milliseconds", result))
                    self.assertLessEqual(settled_ms - stall_ms, 250, (*context, "settled milliseconds", result))
                return result, check_timing
        finally:
            trace.close()

    def test_every_reachable_disclosure_rapid_burst(self):
        records, coverage = [], {}
        path = Path(self.folder.name) / "settings.json"
        before = path.read_bytes()
        for width in (640, 900, 1400):
            self.window.resize(width, 900)
            for page in pages_win.KEYS:
                self.window._select_page(page)
                self.settle_disclosures()
                root = self.window.stack.currentWidget()
                ledger = self.window._page_ledgers.get(page)
                for item, capability in getattr(ledger, "_records", ()):
                    if not hasattr(ledger, "register"):
                        # Grouped disclosures are measured through their live wells below.
                        self.assertTrue(mounted_section_owner(ledger, capability).isAncestorOf(capability.controls),
                                        (page, capability.key))
                        continue
                    if item is None or item.isHidden() or ledger.always_open:
                        continue
                    detail = item.data(0, Qt.ItemDataRole.UserRole + 3)
                    if detail is None:
                        continue
                    shown = capability.state()
                    initial = item.isExpanded()
                    def mouse_item(action):
                        rect = ledger.register.visualItemRect(item)
                        action(ledger.register.viewport(), Qt.MouseButton.LeftButton,
                               pos=QPoint(rect.left() + 20, rect.center().y()), delay=0)
                    for _ in range(2):
                        mouse_item(QTest.mouseClick)
                        self.settle_disclosures()
                        document = root.widget() if isinstance(root, QScrollArea) else root
                        observed = [ledger.register, ledger.register.viewport(), document]
                        for tree_item in (item, detail):
                            editor = ledger.register.itemWidget(tree_item, 0)
                            if editor is not None:
                                observed.extend((editor, *editor.findChildren(QWidget)))
                        fit_targets = [(ledger, "_fit_document")]
                        if hasattr(root, "column_fit"):
                            fit_targets.append((root.column_fit, "_fit_impl"))
                        elapsed = self.rapid_clicks(
                            lambda: mouse_item(QTest.mousePress), lambda: mouse_item(QTest.mouseRelease), item.isExpanded,
                            lambda: (ledger.register.visualItemRect(item).getRect(),
                                     ledger.register.visualItemRect(detail).getRect() if item.isExpanded() else None,
                                     ledger.register.height()), (page, capability.key), observed, fit_targets)
                        records.append(dict(width=width, page=page, title=capability.key, kind="ledger item",
                                            opened=item.isExpanded(), clicks=20, **elapsed))
                        self.assertEqual(capability.state(), shown)
                        self.assertEqual(path.read_bytes(), before)
                    self.assertEqual(item.isExpanded(), initial)
                coverage[page] = []
                self.exercise_visible_folds(page, root, ledger, coverage, path, before, 0, burst_records=records)
                if page == "crossing":
                    QTest.mouseClick(self.window.crossing_extra_button, Qt.MouseButton.LeftButton)
                    self.settle_disclosures()
                    self.assertTrue(ledger.showing_extras)
                    self.exercise_visible_folds(page, root, ledger, coverage, path, before, 0, burst_records=records)
                    QTest.mouseClick(ledger.back_button, Qt.MouseButton.LeftButton)
                    self.settle_disclosures()
                    self.assertFalse(ledger.showing_extras)
                    QTest.mouseClick(ledger.advanced_edges_button, Qt.MouseButton.LeftButton)
                    self.settle_disclosures()
                    self.assertTrue(ledger.showing_advanced_edges)
                    self.exercise_visible_folds(page, root, ledger, coverage, path, before, 0, burst_records=records)
                    QTest.mouseClick(ledger.advanced_back_button, Qt.MouseButton.LeftButton)
                    self.settle_disclosures()
                    self.assertFalse(ledger.showing_advanced_edges)
        self.output("qt-rapid-bursts.json", records)
        for width in (640, 900, 1400):
            found = [record for record in records if record["width"] == width]
            from core import feature_flags
            self.assertTrue(found, width)
            if feature_flags.BEAM_ENABLED:
                self.assertTrue(any(record["kind"] == "_Details" for record in found), width)
                self.assertTrue(any(record["kind"] == "_Details" and record["page"] == "crossing"
                                    and record["title"] == "Previous desktop shortcut" for record in found), width)
            self.assertTrue(any(record["title"] == "Crossing routes by computer" for record in found), width)

    def test_previous_shortcut_geometry_timing(self):
        import feature_details
        self.window.resize(640, 900)
        self.window._select_page("crossing")
        self.settle_disclosures()
        page = self.window._page_ledgers["crossing"]
        QTest.mouseClick(self.window.crossing_extra_button, Qt.MouseButton.LeftButton)
        self.settle_disclosures()
        fold = next(fold for fold in page.findChildren(feature_details._Details)
                    if fold.toggle.accessibleName() == "Previous desktop shortcut")
        ancestors, parent = [], fold.parentWidget()
        while parent is not None:
            if isinstance(parent, feature_details._Details):
                ancestors.append(parent)
            parent = parent.parentWidget()
        for parent in reversed(ancestors):
            if not parent.toggle.isChecked():
                QTest.mouseClick(parent.toggle, Qt.MouseButton.LeftButton)
                self.settle_disclosures()
        if not fold.toggle.isChecked():
            QTest.mouseClick(fold.toggle, Qt.MouseButton.LeftButton)
            self.settle_disclosures()
        path = Path(self.folder.name) / "settings.json"
        saved = path.read_bytes()
        records = []
        for opened in (False, True):
            if fold.toggle.isChecked() != opened:
                QTest.mouseClick(fold.toggle, Qt.MouseButton.LeftButton)
                self.settle_disclosures()
            root = self.window.stack.currentWidget()
            document = root.widget() if isinstance(root, QScrollArea) else root
            observed = [fold, *fold.findChildren(QWidget), document]
            following = self.flow_after(fold, root)
            if following is not None:
                observed.append(following)
            values = self.setting_values(root, {fold.toggle, *(parent.toggle for parent in ancestors)})
            result = self.rapid_clicks(
                lambda: QTest.mousePress(fold.toggle, Qt.MouseButton.LeftButton, delay=0),
                lambda: QTest.mouseRelease(fold.toggle, Qt.MouseButton.LeftButton, delay=0),
                lambda: (fold.toggle.isChecked(), not fold.content.isHidden()),
                lambda: (fold.geometry().getRect(), fold.content.geometry().getRect() if opened else None,
                         document.height()), ("crossing", fold.toggle.accessibleName(), opened), observed,
                [(page.scroll.column_fit, "_fit_impl")])
            records.append(dict(opened=opened, **result))
            self.assertEqual(self.setting_values(root, {fold.toggle, *(parent.toggle for parent in ancestors)}), values)
            self.assertEqual(path.read_bytes(), saved)
        self.output("qt-isolated-previous-burst.json", records)

    def test_geometry_timing_rejects_slow_fit_without_events(self):
        target = QWidget()
        owner = types.SimpleNamespace(fit=lambda: time.sleep(.260))
        releases = 0
        def release():
            nonlocal releases
            releases += 1
            if releases % 20 == 0:
                # Every re-measured attempt meets the same slow fit, so the retry cannot hide it.
                QTimer.singleShot(0, owner.fit)
        try:
            with patch.object(self, "output") as output:
                with self.assertRaisesRegex(AssertionError, "settled milliseconds"):
                    self.rapid_clicks(lambda: None, release, lambda: False, lambda: target.size().toTuple(),
                                      ("injected slow fit",), [target], [(owner, "fit")])
                result = output.call_args.args[1]
                self.assertEqual(result["geometry_changes"], 0)
                self.assertGreater(result["fits"][0]["duration_ms"], 250)
        finally:
            target.deleteLater()

    def test_host_stall_counts_only_unexplained_gaps(self):
        stall = ND1Rows.host_stall_ms
        # Regular 5 ms ticks with 1 ms of thread time each: jitter only.
        steady = [(i * .005, i * .001) for i in range(50)]
        self.assertEqual(stall(steady, [], 1.), 0.)
        # A 105 ms gap with 2 ms of thread time: 105 - 5 - 2 - 4 = 94 ms of host stall.
        gap = [(0., 0.), (.105, .002)]
        self.assertAlmostEqual(stall(gap, [], 1.), 94., places=6)
        # The same gap spent in a measured fit (even a sleeping one) is the app's time.
        self.assertEqual(stall(gap, [("fit", 0., .100)], 1.), 0.)
        # The same gap spent on the GUI thread's CPU is the app's time.
        self.assertEqual(stall([(0., 0.), (.105, .100)], [], 1.), 0.)
        # Stalls after the settle point do not count.
        self.assertEqual(stall(gap, [], 0.), 0.)

    def test_active_crossing_deck_matches_full_fit(self):
        import feature_details
        baseline = ND1Rows()
        baseline.setUp()
        records = []
        try:
            full_page = baseline.window._page_ledgers["crossing"]
            def full_height():
                widgets.fit_height_for_width(full_page)
                deck = full_page.extras if full_page.showing_extras else full_page.main
                return deck.heightForWidth(max(1, full_page.width()))
            full_page.natural_height = full_height
            for case in (self, baseline):
                case.window._select_page("crossing")
                case.settle_disclosures()
            def act(case, action, value):
                page = case.window._page_ledgers["crossing"]
                if action == "resize":
                    case.window.resize(value, 900)
                elif action == "extras":
                    button = case.window.crossing_extra_button if value else page.back_button
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                elif action == "custom":
                    QTest.mouseClick(page.other_ways_button, Qt.MouseButton.LeftButton)
                    QTest.mouseClick(page.ways_help_button, Qt.MouseButton.LeftButton)
                elif action == "nested":
                    fold = next((fold for fold in page.findChildren(feature_details._Details)
                                 if fold.toggle.accessibleName() == "Normal desktop shortcut"
                                 and fold.toggle.isVisibleTo(page)), None)
                    if fold is not None:
                        QTest.mouseClick(fold.toggle, Qt.MouseButton.LeftButton)
                elif action == "open details":
                    while True:
                        fold = next((fold for fold in page.findChildren(feature_details._Details)
                                     if fold.toggle.isVisibleTo(page) and not fold.toggle.isChecked()), None)
                        if fold is None:
                            break
                        QTest.mouseClick(fold.toggle, Qt.MouseButton.LeftButton)
                        case.settle_disclosures()
                case.settle_disclosures()
            def snapshot(case):
                page = case.window._page_ledgers["crossing"]
                controls = []
                for control in case.setting_values(page, set()):
                    if not control.isVisibleTo(page):
                        continue
                    rect = control.rect()
                    rect.moveTopLeft(control.mapTo(page, QPoint()))
                    self.assertTrue(page.rect().contains(rect), (control.accessibleName(), rect))
                    controls.append((type(control).__name__, control.accessibleName(), rect.getRect()))
                folds = []
                for fold in details_in(page):
                    button, body = details_parts(fold)
                    if button.isVisibleTo(page):
                        folds.append((button.text(), button.isChecked(), button.geometry().getRect(),
                                      body.geometry().getRect() if not body.isHidden() else None))
                return dict(page=page.size().toTuple(), scroll=page.scroll.verticalScrollBar().maximum(),
                            controls=sorted(controls), folds=sorted(folds))
            steps = [("resize", 900), ("resize", 1400), ("custom", None), ("resize", 640),
                     ("extras", True), ("open details", None), ("nested", None), ("nested", None),
                     ("resize", 1400), ("extras", False), ("resize", 640), ("extras", True),
                     ("resize", 900), ("extras", False)]
            for action, value in steps:
                for case in (self, baseline):
                    act(case, action, value)
                actual, expected = snapshot(self), snapshot(baseline)
                self.assertEqual(actual, expected, (action, value))
                records.append(dict(action=action, value=value, size=actual["page"], scroll=actual["scroll"],
                                    controls=len(actual["controls"]), folds=len(actual["folds"])))
            self.output("qt-active-deck-geometry.json", records)
        finally:
            baseline.tearDown()

    def test_all_reachable_rich_pill_geometry(self):
        records, coverage = [], {}
        path = Path(self.folder.name) / "settings.json"
        before = path.read_bytes()
        for width in (640, 900, 1400):
            self.window.resize(width, 900)
            for page in pages_win.KEYS:
                self.window._select_page(page)
                self.settle_disclosures()
                root = self.window.stack.currentWidget()
                ledger = self.window._page_ledgers.get(page)
                coverage[page] = []
                self.exercise_visible_folds(page, root, ledger, coverage, path, before, 0, records)
                if page == "crossing":
                    QTest.mouseClick(self.window.crossing_extra_button, Qt.MouseButton.LeftButton)
                    self.settle_disclosures()
                    self.assertTrue(ledger.showing_extras)
                    self.exercise_visible_folds(page, root, ledger, coverage, path, before, 0, records)
                    QTest.mouseClick(ledger.back_button, Qt.MouseButton.LeftButton)
                    self.settle_disclosures()
                    self.assertFalse(ledger.showing_extras)
        self.output("qt-rich-pill-geometry.json", records)
        for width in (640, 900, 1400):
            found = [record for record in records if record["width"] == width]
            self.assertTrue(found, width)
            self.assertIn("OptionRow", {record["kind"] for record in found}, width)
            self.assertIn("DisclosureRow", {record["kind"] for record in found}, width)
            self.assertTrue(any(record.get("following_push") is not None for record in found), width)

    @staticmethod
    def flow_after(widget, root):
        def owning_layout(layout, child):
            if layout is None:
                return None
            if layout.indexOf(child) >= 0:
                return layout
            for index in range(layout.count()):
                found = owning_layout(layout.itemAt(index).layout(), child)
                if found is not None:
                    return found
            return None

        while widget is not root and widget.parentWidget() is not None:
            parent = widget.parentWidget()
            layout = owning_layout(parent.layout(), widget)
            if isinstance(layout, QBoxLayout) and layout.direction() == QBoxLayout.Direction.TopToBottom:
                index = layout.indexOf(widget)
                if index < 0:
                    widget = parent
                    continue
                for next_index in range(index + 1, layout.count()):
                    following = layout.itemAt(next_index).widget()
                    if following is not None and following.isVisibleTo(root):
                        return following
            widget = parent
        return None

    def setting_values(self, root, excluded):
        values = {}
        def visit(control):
            if isinstance(control, widgets.SettingValuePill):
                values[control] = self.value_of(control)
            if isinstance(control, (QAbstractButton, QAbstractSpinBox, QComboBox, QLineEdit, QPlainTextEdit, QSlider)):
                if control not in excluded:
                    values[control] = self.value_of(control)
                return
            if isinstance(control, QAbstractItemView):
                values[control] = self.value_of(control)
                model = control.model()
                if model is not None:
                    def visit_indexes(parent):
                        for row in range(model.rowCount(parent)):
                            for column in range(model.columnCount(parent)):
                                index = model.index(row, column, parent)
                                editor = control.indexWidget(index)
                                if editor is not None:
                                    visit(editor)
                            visit_indexes(model.index(row, 0, parent))
                    visit_indexes(control.rootIndex())
                return
            if isinstance(control, QTabBar):
                values[control] = self.value_of(control)
                return
            # A Figure is a QLabel; it counted only while a grouped row wrapped it in a well.
            if isinstance(control, widgets.Figure):
                values[control] = self.value_of(control)
                return
            if isinstance(control, QLabel):
                parent = control.parentWidget()
                while parent is not None and parent is not root and parent.property("vernier") != "well":
                    if isinstance(parent, OptionRow) and parent.control is control:
                        values[control] = self.value_of(control)
                        return
                    parent = parent.parentWidget()
                if control.property("vernier") == "readout" or parent is not None and parent.property("vernier") == "well":
                    values[control] = self.value_of(control)
                return
            if isinstance(control, widgets.Figure):
                values[control] = self.value_of(control)
                return
            for child in control.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
                visit(child)
        visit(root)
        return values

    def test_collector_reads_embedded_ledger_editor(self):
        self.window._select_page("features")
        self.settle()
        root = self.window.stack.currentWidget()
        ledger = self.window._page_ledgers["features"]
        editor = self.window.speed_sliders["pointer_speed"]
        pointer = next(capability.controls for _, capability in ledger._records
                       if capability.key == "pointer-speed")
        self.assertTrue(pointer.isAncestorOf(editor))
        path = Path(self.folder.name) / "settings.json"
        saved = path.read_bytes()
        summaries = [capability.state() for _, capability in ledger._records]
        before = self.setting_values(root, set())
        original = editor.value()
        with QSignalBlocker(editor):
            editor.setValue(original + 1)
        self.assertNotEqual(editor.value(), original)
        self.assertEqual([capability.state() for _, capability in ledger._records], summaries)
        self.assertEqual(path.read_bytes(), saved)
        self.assertNotEqual(self.setting_values(root, set()), before)

    def test_collector_reads_rich_summary_text(self):
        self.window._select_page("transfers")
        for disclosure in self.window._page_ledgers["transfers"].disclosures:
            disclosure.set_open(True)
        self.settle_disclosures()
        root = self.window.stack.currentWidget()
        portal = self.window.pinned_portal_settings
        summary = portal.idle_opacity_figure
        row = next(row for row in root.findChildren(OptionRow) if row.control is summary)
        self.assertTrue(row.title.text().strip())
        self.assertTrue(summary.isVisibleTo(root))
        self.assertTrue(row.header.isAncestorOf(summary))
        saved = (Path(self.folder.name) / "settings.json").read_bytes()
        editor_values = self.setting_values(portal.idle_opacity, set())
        before = self.setting_values(root, {summary})
        self.assertIn(summary, before)
        summary.setText("Synthetic summary only")
        self.assertEqual(self.setting_values(portal.idle_opacity, set()), editor_values)
        self.assertEqual((Path(self.folder.name) / "settings.json").read_bytes(), saved)
        self.assertNotEqual(self.setting_values(root, {summary}), before)

    def test_collector_reads_readonly_pill_value(self):
        self.window._select_page("computers")
        self.window.sharing_more.set_open(True)
        self.settle_disclosures()
        root = self.window.stack.currentWidget()
        control = self.window.same_state_labels['crossing']
        row = next(row for row in root.findChildren(OptionRow)
                   if row.control is control)
        self.assertTrue(control.isVisibleTo(root))
        self.assertTrue(row.title.text().strip())
        self.assertTrue(row.header.isAncestorOf(control))
        saved = (Path(self.folder.name) / "settings.json").read_bytes()
        before = self.setting_values(root, set())
        self.assertIn(control, before)
        control.setText(control.text() + " synthetic")
        self.assertEqual((Path(self.folder.name) / "settings.json").read_bytes(), saved)
        self.assertNotEqual(self.setting_values(root, set()), before)

    def test_collector_reads_compound_recorder_value(self):
        for page, recorder_type in (("features", widgets.InputRecorder), ("crossing", widgets.JumpKeyRecorder)):
            with self.subTest(recorder=recorder_type.__name__):
                self.window._select_page(page)
                self.settle()
                root = self.window.stack.currentWidget()
                if page == "features":
                    recorder = self.window.ignored_recorder
                    ledger = self.window._page_ledgers[page]
                    row = ledger.local_disclosure
                    self.assertTrue(row.well.isAncestorOf(recorder))
                    if not row.is_open:
                        QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
                        self.settle()
                    capability = next(cap for _, cap in ledger._records if cap.key == "ignored-inputs")
                    summaries = lambda: (row.title.text(), capability.state())
                else:
                    ledger = self.window._page_ledgers[page]
                    ledger.show_advanced_edges(True)
                    self.settle()
                    QTest.mouseClick(ledger.other_ways_button, Qt.MouseButton.LeftButton)
                    recorder = self.window.crossing_ledger.findChild(recorder_type)
                    summaries = lambda: self.window.crossing_ledger.accessibleName()
                self.settle()
                self.assertIsInstance(recorder, recorder_type)
                self.assertTrue(recorder.isVisibleTo(root))
                saved = (Path(self.folder.name) / "settings.json").read_bytes()
                shown = summaries()
                before = self.setting_values(root, set())
                self.assertIn(recorder, before)
                recorder.key.setText("Synthetic displayed key only")
                self.assertEqual(summaries(), shown)
                self.assertEqual((Path(self.folder.name) / "settings.json").read_bytes(), saved)
                self.assertNotEqual(self.setting_values(root, set()), before)

    def test_collector_reads_flat_capability_state(self):
        self.window._select_page("features")
        self.settle()
        root = self.window.stack.currentWidget()
        ledger = self.window._page_ledgers["features"]
        capability = next(capability for _, capability in ledger._records
                          if capability.key == "pointer-speed")
        state_label = self.window.speed_readouts["pointer_speed"]
        self.assertTrue(capability.controls.isAncestorOf(state_label))
        self.assertTrue(state_label.isVisibleTo(root))
        path = Path(self.folder.name) / "settings.json"
        saved, model = path.read_bytes(), capability.state()
        editor_values = self.setting_values(self.window.speed_sliders["pointer_speed"], set())
        before = self.setting_values(root, set())
        self.assertIn(state_label, before)
        state_label.setText("Synthetic displayed state only")
        self.assertEqual(capability.state(), model)
        self.assertEqual(self.setting_values(self.window.speed_sliders["pointer_speed"], set()), editor_values)
        self.assertEqual(path.read_bytes(), saved)
        self.assertEqual(self.setting_values(root, set())[state_label], "Synthetic displayed state only")
        self.assertNotEqual(self.setting_values(root, set()), before)

    def test_action_button_style_measurement_preserves_geometry(self):
        source = Path(__file__).with_name("fixtures").joinpath("action_button_before_chrome.py").read_text()
        namespace = dict(widgets.__dict__)
        tree = ast.parse(source)
        exec(compile(tree, "action_button_before_chrome.py", "exec"), namespace)
        before_type = type("BeforeActionButton", (widgets.ActionButton,),
                           {node.name: namespace[node.name] for node in tree.body if isinstance(node, ast.FunctionDef)})
        before, after = before_type(), widgets.ActionButton()
        original_dark = theme.is_dark()
        comparisons = 0
        try:
            for dark in (False, True):
                theme.set_dark(dark)
                for button in (before, after):
                    button.setStyleSheet(theme.stylesheet())
                    button.setCheckable(True)
                for kind in ("primary", "secondary", "choice"):
                    for button in (before, after):
                        button.setProperty("vernier", kind)
                        button.style().unpolish(button)
                        button.style().polish(button)
                        if button is after and kind != "choice":
                            self.assertEqual(button.maximumWidth(), button.sizeHint().width())
                            self.assertLessEqual(button.maximumWidth(), 240)
                        # Compare the HFW implementations under the same cap. WIDEWIN gives
                        # ordinary ActionButtons an intrinsic cap, while this test measures
                        # only whether the cached calculation matches the previous calculation.
                        button.setMaximumWidth(240)
                    for text in ("Pair", "Manage computer permissions and crossing shortcuts",
                                 "First line\nSecond line", "Cafe\u0301 combining", "中文 日本語 العربية"):
                        for button in (before, after):
                            button.setText(text)
                            if button is after and kind != "choice":
                                self.assertEqual(button.maximumWidth(), button.sizeHint().width())
                                self.assertLessEqual(button.maximumWidth(), 240)
                            button.setMaximumWidth(240)
                        for checked, enabled in ((False, True), (True, True), (True, False)):
                            for point_size, minimum in ((10, 28), (17, 46)):
                                for button in (before, after):
                                    button.setChecked(checked)
                                    button.setEnabled(enabled)
                                    button.setFont(theme.font(point_size))
                                    button.setMinimumHeight(minimum)
                                if kind != "choice":
                                    self.assertEqual(after.maximumWidth(), after.sizeHint().width())
                                    self.assertLessEqual(after.maximumWidth(), 240)
                                for button in (before, after):
                                    button.setMaximumWidth(240)
                                exact = before.fontMetrics().horizontalAdvance(text) + before._chrome()
                                widths = (1, 30, max(1, exact - 1), exact, exact + 1, 1000)
                                for width in widths:
                                    self.assertEqual(after.heightForWidth(width), before.heightForWidth(width),
                                                     (dark, kind, text, checked, enabled, point_size, minimum, width))
                                    comparisons += 1
                                self.assertEqual(after.sizeHint(), before.sizeHint())
            with patch.object(widgets, "QStyleOptionButton", wraps=widgets.QStyleOptionButton) as option, \
                    patch.dict(namespace, {"QStyleOptionButton": option}):
                before.heightForWidth(120)
                old_queries = option.call_count
                option.reset_mock()
                after.heightForWidth(120)
                new_queries = option.call_count
            self.output("qt-action-button-measurement.json", dict(comparisons=comparisons,
                        old_style_queries_per_hfw=old_queries, style_queries_per_hfw=new_queries))
        finally:
            theme.set_dark(original_dark)
            before.deleteLater()
            after.deleteLater()

    def test_recursive_values_smoke(self):
        original = self.exercise_visible_folds
        def smoke(page, root, ledger, coverage, path, before, cycles):
            return original(page, root, ledger, coverage, path, before, max(3, cycles))
        with patch.object(self, "exercise_visible_folds", side_effect=smoke), \
                patch.dict(os.environ, {"ND1_SOAK_SECONDS": "0"}):
            self.test_disclosure_soak()

    def test_crossing_custom_disclosures_attach_and_push(self):
        records = []
        self.window._select_page("crossing")
        page = self.window._page_ledgers["crossing"]
        page.show_advanced_edges(True)
        before = (Path(self.folder.name) / "settings.json").read_bytes()
        for width in (640, 900, 1400):
            self.window.resize(width, 900)
            self.settle_disclosures()
            for group in (page.other_disclosure, page.ways_disclosure):
                button, body = group.button, group.well
                closed_height = group.height()
                following = self.flow_after(group, page)
                self.assertIsNotNone(following)
                initial_y = following.mapTo(page, QPoint()).y()
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                self.settle_disclosures()
                self.assert_natural_disclosure_geometry(group, button, body, "crossing", button.accessibleName())
                head = button.rect()
                head.moveTopLeft(button.mapTo(page, QPoint()))
                detail = body.rect()
                detail.moveTopLeft(body.mapTo(page, QPoint()))
                record = dict(width=width, title=button.accessibleName(), header=list(head.getRect()),
                              body=list(detail.getRect()), push=following.mapTo(page, QPoint()).y() - initial_y)
                records.append(record)
                self.assertTrue(button.isChecked(), record)
                self.assertFalse(body.isHidden(), record)
                self.assertEqual(record["push"], group.height() - closed_height, record)
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                self.settle_disclosures()
                self.assertFalse(button.isChecked())
                self.assertTrue(body.isHidden())
                self.assertEqual(following.mapTo(page, QPoint()).y(), initial_y)
                self.assertEqual((Path(self.folder.name) / "settings.json").read_bytes(), before)
        self.output("qt-crossing-custom-folds.json", records)

    def test_standard_details_attach(self):
        import feature_details
        records = []
        for width in (640, 900, 1400):
            self.window.resize(width, 900)
            for page in pages_win.KEYS:
                self.window._select_page(page)
                self.settle_disclosures()
                root = self.window.stack.currentWidget()
                for fold in root.findChildren(feature_details._Details):
                    if not fold.toggle.isVisibleTo(root):
                        continue
                    self.assertEqual(fold.toggle.arrowType(),
                                     Qt.ArrowType.UpArrow if fold.toggle.isChecked() else Qt.ArrowType.DownArrow)
                    QTest.mouseClick(fold.toggle, Qt.MouseButton.LeftButton)
                    self.settle_disclosures()
                    self.assertEqual(fold.toggle.arrowType(), Qt.ArrowType.UpArrow)
                    self.assert_natural_disclosure_geometry(fold, fold.toggle, fold.content,
                                                            page, fold.toggle.accessibleName())
                    records.append(dict(width=width, page=page, title=fold.toggle.accessibleName(),
                                        header=list(fold.toggle.geometry().getRect()),
                                        body=list(fold.content.geometry().getRect())))
                    QTest.mouseClick(fold.toggle, Qt.MouseButton.LeftButton)
                    self.settle_disclosures()
                    self.assertEqual(fold.toggle.arrowType(), Qt.ArrowType.DownArrow)
        self.output("qt-standard-details.json", records)
        from core import feature_flags
        if feature_flags.BEAM_ENABLED:
            self.assertTrue(records)

    @staticmethod
    def value_of(control):
        if isinstance(control, widgets.SettingValuePill):
            return (control.summary.text() if control.summary is not None else
                    tuple(label.text() for label in control.findChildren(QLabel)))
        if isinstance(control, (widgets.InputRecorder, widgets.JumpKeyRecorder)):
            return control.key.text(), control.hint.text(), control.armed
        if isinstance(control, QAbstractItemView):
            def index_value(index):
                path = []
                current = index
                while current.isValid():
                    path.append((current.row(), current.column()))
                    current = current.parent()
                return tuple(reversed(path)), index.data(Qt.ItemDataRole.DisplayRole)
            selection = control.selectionModel()
            return (index_value(control.currentIndex()),
                    tuple(sorted(index_value(index) for index in selection.selectedIndexes())) if selection else ())
        if isinstance(control, QTabBar):
            index = control.currentIndex()
            return index, control.tabText(index) if index >= 0 else "", control.tabData(index) if index >= 0 else None
        if isinstance(control, QLabel):
            return control.text()
        if isinstance(control, QComboBox):
            return control.currentIndex(), control.currentText()
        if isinstance(control, (QAbstractSpinBox, QSlider)):
            return control.value()
        if isinstance(control, QLineEdit):
            return control.text()
        if isinstance(control, QPlainTextEdit):
            return control.toPlainText()
        if isinstance(control, widgets._SegmentedView):
            return tuple((button.text(), button.isChecked()) for button in control.buttons)
        if isinstance(control, QAbstractButton):
            return control.isChecked()
        if isinstance(control, QWidget):
            values = []
            for child in control.findChildren(QWidget):
                if isinstance(child, QAbstractButton):
                    values.append((type(child).__name__, child.isChecked()))
                elif isinstance(child, QComboBox):
                    values.append((type(child).__name__, child.currentIndex(), child.currentText()))
                elif isinstance(child, QLabel):
                    values.append((type(child).__name__, child.text()))
            if values:
                return tuple(values)
            raise TypeError(f"no state snapshot for composite {type(control).__name__}")
        raise TypeError(f"no state snapshot for {type(control).__name__}")

    def assert_grouped_control_owner(self, control, root):
        row = control.parentWidget()
        legacy = None
        while row is not None and not isinstance(row, OptionRow):
            if legacy is None and isinstance(row, widgets.FormRow):
                legacy = row
            row = row.parentWidget()
        self.assertIsNotNone(row, (type(control).__name__, control.accessibleName()))
        self.assertTrue(root.isAncestorOf(row))
        self.assertTrue(row.isVisibleTo(root))
        self.assertTrue(control.isVisibleTo(root))
        self.assertGreater(control.width(), 0)
        self.assertGreater(control.height(), 0)
        if row.title.text().strip():
            self.assertTrue(row.title.isVisibleTo(root))
        else:
            self.assertIsNotNone(row.content_only, (control.accessibleName(), control.text()))
            self.assertFalse(row.header.isVisibleTo(root))
            self.assertTrue(row.content_only is control or row.content_only.isAncestorOf(control))
            if legacy is not None:
                self.assertTrue(legacy.heading.text().strip())
                self.assertTrue(legacy.heading.isVisibleTo(root))
                self.assertTrue(legacy.control is control or legacy.control.isAncestorOf(control))
                self.assertTrue(legacy.rect().contains(
                    QRect(legacy.heading.mapTo(legacy, QPoint()), legacy.heading.size())))
                self.assertTrue(legacy.rect().contains(QRect(control.mapTo(legacy, QPoint()), control.size())))
            else:
                self.assertTrue(control.text().strip(), (type(control).__name__, control.accessibleName()))
                accessible = QAccessible.queryAccessibleInterface(control)
                self.assertIsNotNone(accessible)
                self.assertTrue(accessible.text(QAccessible.Text.Name).strip())
                if control.accessibleName():
                    self.assertEqual(accessible.text(QAccessible.Text.Name), control.accessibleName())
        if row.control is control:
        # The control sits bare in its row, not in a fixed box.
            self.assertIs(control.parentWidget(), row.header)
        else:
            self.assertIsNone(row.control)
            holder = control
            while holder.parentWidget() is not row and holder.parentWidget() is not None:
                holder = holder.parentWidget()
            self.assertIs(holder.parentWidget(), row)
            self.assertIsNot(holder, row.header)
            self.assertGreaterEqual(row.body.indexOf(holder), 0)
            self.assertTrue(holder.isAncestorOf(control))
        self.assertTrue(row.rect().contains(QRect(control.mapTo(row, QPoint()), control.size())))
        return row

    def test_title_switches(self):
        covered = []
        for width in (640, 900, 1400):
            self.window.resize(width, 900)
            for page, ledger in self.window._page_ledgers.items():
                if not hasattr(ledger, "register"):
                    self.window._select_page(page)
                    self.settle()
                    for _item, capability in ledger._records:
                        toggle = capability.toggle
                        owner = mounted_section_owner(ledger, capability)
                        if (toggle is None or not toggle.isVisibleTo(owner) or not toggle.isEnabled()):
                            continue
                        row = self.assert_grouped_control_owner(toggle, owner)
                        self.assertTrue(capability.controls is row or capability.controls.isAncestorOf(row),
                                        (page, capability.key, width))
                        disclosures = {fold: fold.is_open for fold in ledger.findChildren(DisclosureRow)}
                        before = toggle.isChecked()
                        QTest.mouseClick(toggle, Qt.MouseButton.LeftButton)
                        self.settle()
                        self.assertNotEqual(toggle.isChecked(), before, (page, capability.key, width))
                        self.assertEqual({fold: fold.is_open for fold in disclosures}, disclosures,
                                         (page, capability.key, width))
                        QTest.mouseClick(toggle, Qt.MouseButton.LeftButton)
                        self.settle()
                        self.assertEqual(toggle.isChecked(), before, (page, capability.key, width))
                        self.assertEqual({fold: fold.is_open for fold in disclosures}, disclosures,
                                         (page, capability.key, width))
                        covered.append(dict(page=page, key=capability.key, width=width))
                    continue
                self.window._select_page(page)
                self.settle()
                for item, capability in ledger._records:
                    toggle = capability.toggle
                    if (toggle is None or not toggle.isVisibleTo(ledger) or not toggle.isEnabled()
                            or item.isHidden()):
                        continue
                    before, expanded = toggle.isChecked(), item.isExpanded()
                    QTest.mouseClick(toggle, Qt.MouseButton.LeftButton)
                    self.settle()
                    self.assertNotEqual(toggle.isChecked(), before, (page, capability.key, width))
                    self.assertEqual(item.isExpanded(), expanded, (page, capability.key, width))
                    QTest.mouseClick(toggle, Qt.MouseButton.LeftButton)
                    self.settle()
                    self.assertEqual(toggle.isChecked(), before, (page, capability.key, width))
                    covered.append(dict(page=page, key=capability.key, width=width))
        self.output("qt-title-switches.json", covered)
        self.assertTrue(covered)

    def test_large_editors_remain_visible_below_value_bands(self):
        checked = []
        plain_widths = set()
        for width in (640, 900, 1400):
            self.window.resize(width, 900)
            for page, ledger in self.window._page_ledgers.items():
                if not hasattr(ledger, "register"):
                    self.window._select_page(page)
                    editors = ({
                        "modifiers": self.window.modifier_choice.view,
                        "ignored-inputs": self.window.ignored_recorder,
                        "media-keys": self.window.route_media_target,
                    } if page == "features" else
                        {"frame-rate": self.window.frame_rate_choice.view} if page == "design" else {})
                    for key, editor in editors.items():
                        capability = next(capability for _, capability in ledger._records
                                          if capability.key == key)
                        owner = capability.controls
                        if isinstance(owner, DisclosureRow) and not owner.is_open:
                            QTest.mouseClick(owner.button, Qt.MouseButton.LeftButton)
                        self.settle_disclosures()
                        root = self.window.stack.currentWidget()
                        self.assertTrue(mounted_section_owner(ledger, capability).isAncestorOf(owner),
                                        (page, key, width))
                        self.assertTrue(owner.isAncestorOf(editor), (page, key, width))
                        self.assertTrue(editor.isVisibleTo(root), (page, key, width))
                        self.assertGreater(editor.width(), 0)
                        self.assertGreater(editor.height(), 0)
                        if editor.hasHeightForWidth():
                            self.assertGreaterEqual(editor.height(), editor.heightForWidth(editor.width()),
                                                    (page, key, width))
                        self.assertTrue(owner.rect().contains(
                            QRect(editor.mapTo(owner, QPoint()), editor.size())), (page, key, width))
                        parent = editor.parentWidget()
                        while parent is not None and parent is not owner:
                            if isinstance(parent, widgets.SettingValuePill):
                                self.assertIsNone(parent.summary, (page, key, width))
                            parent = parent.parentWidget()
                        self.assertIs(parent, owner)
                        before = (owner.geometry().getRect(), editor.geometry().getRect(),
                                  self.setting_values(owner, set()))
                        saved = (Path(self.folder.name) / "settings.json").read_bytes()
                        title = (owner.findChild(QLabel, options=Qt.FindChildOption.FindDirectChildrenOnly)
                                 if key == "frame-rate" else owner.title)
                        self.assertIsNotNone(title, (page, key, width))
                        self.assertTrue(title.text().strip(), (page, key, width))
                        self.assertTrue(title.isVisibleTo(root), (page, key, width))
                        for _ in range(20):
                            QTest.mouseClick(title, Qt.MouseButton.LeftButton)
                        self.settle_disclosures()
                        self.assertEqual((owner.geometry().getRect(), editor.geometry().getRect(),
                                          self.setting_values(owner, set())), before)
                        self.assertEqual((Path(self.folder.name) / "settings.json").read_bytes(), saved)
                        checked.append(dict(page=page, key=key, width=width))
                        if key == "frame-rate":
                            plain_widths.add(width)
                    continue
                self.window._select_page(page)
                self.settle()
                for item, capability in ledger._records:
                    row = ledger.register.itemWidget(item, 0)
                    pill = getattr(row, "control_well", None)
                    if page == "design" and capability.key == "frame-rate":
                        self.assertIs(row.control, self.window.frame_rate_choice.view)
                        self.assertNotIsInstance(pill, widgets.SettingValuePill)
                        self.assertTrue(row.control.isVisibleTo(row), width)
                        self.assertGreaterEqual(row.height(), SETTINGS_ROW_HEIGHT, width)
                        words = row.words.geometry()
                        control = pill.geometry()
                        self.assertFalse(control.intersects(words), width)
                        self.assertTrue(row.header.rect().contains(control), width)
                        plain_widths.add(width)
                        continue
                    if not isinstance(pill, widgets.SettingValuePill) or pill.summary is None:
                        continue
                    self.assertIsInstance(pill.summary, QLabel)
                    self.assertEqual(pill.summary.focusPolicy(), Qt.FocusPolicy.NoFocus)
                    self.assertTrue(pill.summary.text().strip(), (page, capability.key, width))
                    if not isinstance(pill.control, QComboBox):
                        self.assertEqual(pill.summary.text(), widgets.tr(capability.state()),
                                         (page, capability.key, width))
                    self.assertTrue(pill.control.isVisibleTo(row), (page, capability.key, width))
                    self.assertEqual((pill.width(), pill.height()), (264, 48))
                    body = pill.details.geometry()
                    header = row.header.geometry()
                    self.assertEqual(body.left(), header.left(), (page, capability.key, width))
                    self.assertEqual(body.right(), header.right(), (page, capability.key, width))
                    self.assertEqual(body.top(), header.bottom() + 1, (page, capability.key, width))
                    self.assertGreaterEqual(row.header.height(), SETTINGS_ROW_HEIGHT, (page, capability.key, width))
                    self.assertLessEqual(body.bottom(), row.height(), (page, capability.key, width))
                    before = (row.geometry().getRect(), body.getRect())
                    for _ in range(20):
                        QTest.mouseClick(pill.summary, Qt.MouseButton.LeftButton)
                    self.settle()
                    self.assertTrue(pill.control.isVisibleTo(row), (page, capability.key, width))
                    self.assertEqual((row.geometry().getRect(), pill.details.geometry().getRect()), before)
                    checked.append(dict(page=page, key=capability.key, width=width))
        self.output("qt-visible-large-editors.json", checked)
        self.assertEqual(plain_widths, {640, 900, 1400})
        self.assertTrue(checked)
        self.assertTrue({("features", "modifiers"), ("features", "ignored-inputs"),
                         ("features", "media-keys")} <=
                        {(item["page"], item["key"]) for item in checked})

    def test_list_switches_use_setting_rows(self):
        missing = []
        for page in pages_win.KEYS:
            if page in ("crossing", "design"):
                continue
            self.window._select_page(page)
            self.settle()
            root = self.window.stack.currentWidget()
            for switch in root.findChildren(widgets.Switch):
                if not switch.isVisibleTo(root):
                    continue
                parent = switch.parentWidget()
                # The Overview owns its rows: a card with a balanced value well, not a settings row.
                while parent is not None and not parent.property("balanced_value_well") and not isinstance(parent, (
                        widgets.FormRow, app_settings.PropertyRow, widgets.SettingValuePill,
                        feature_ledger._InlineCapabilityRow, machines_win.PeerRow, OptionRow)):
                    parent = parent.parentWidget()
                if parent is None:
                    missing.append((page, switch.accessibleName(), switch.text()))
                elif isinstance(parent, OptionRow):
                    self.assertIs(self.assert_grouped_control_owner(switch, root), parent)
        self.output("qt-unwrapped-switches.json", missing)
        self.assertEqual(missing, [])

    def test_rich_editors_keep_their_natural_content(self):
        self.window._select_page("features")
        ledger = self.window._page_ledgers["features"]
        row = ledger.local_disclosure
        self.assertIsInstance(row, DisclosureRow)
        if not row.is_open:
            QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
        self.settle_disclosures()
        root = self.window.stack.currentWidget()
        recorder = self.window.ignored_recorder
        self.assertIsInstance(recorder, widgets.InputRecorder)
        self.assertTrue(row.title.text().strip())
        self.assertTrue(row.well.isAncestorOf(recorder))
        self.assertTrue(recorder.isVisibleTo(root))
        self.assertGreaterEqual(recorder.height(), recorder.heightForWidth(recorder.width()))
        self.assertTrue(row.well.rect().contains(
            QRect(recorder.mapTo(row.well, QPoint()), recorder.size())))
        for child in (recorder.key, recorder.hint):
            self.assertTrue(recorder.rect().contains(child.geometry()), child.geometry())
        self.window._select_page("transfers")
        for disclosure in self.window._page_ledgers["transfers"].disclosures:
            disclosure.set_open(True)
        self.settle_disclosures()
        root = self.window.stack.currentWidget()
        portal = self.window.pinned_portal_settings
        opacity = next(row for row in root.findChildren(OptionRow)
                       if row.control is portal.idle_opacity_figure)
        self.assertEqual(opacity.title.text(), "Visibility when idle")
        self.assertTrue(root.isAncestorOf(opacity))
        self.assertTrue(opacity.control.isVisibleTo(root))
        self.assertEqual(opacity.control.text(), "30 %")
        ruler = portal.idle_opacity
        self.assertIsInstance(ruler, widgets.Ruler)
        self.assertTrue(ruler.isVisibleTo(root))
        self.assertGreater(ruler.height(), 0)
        if ruler.hasHeightForWidth():
            self.assertGreaterEqual(ruler.height(), ruler.heightForWidth(ruler.width()))
        ruler.setValue(45)
        self.settle()
        self.assertEqual(opacity.control.text(), "45 %")

    def test_initial_features_keeps_native_input_and_speed_controls_visible(self):
        self.window._select_page("features")
        saved = (Path(self.folder.name) / "settings.json").read_bytes()
        records = []
        for width in (640, 900, 1400):
            self.window.resize(width, 900)
            self.settle()
            root = self.window.stack.currentWidget()
            controls = [("Input to send", self.window.input_mode_choice.view),
                        *((key, control) for key, control in self.window.speed_sliders.items()),
                        *((key + " reading", control) for key, control in self.window.speed_readouts.items())]
            self.assertEqual(set(self.window.speed_sliders), {"pointer_speed", "scroll_speed"})
            self.assertEqual(len(self.window.input_mode_choice._buttons), 3)
            for name, control in controls:
                self.assertTrue(control.isVisibleTo(root), (width, name, "native control hidden"))
                self.assertTrue(control.parentWidget().rect().contains(control.geometry()), (width, name))
                if control.hasHeightForWidth():
                    self.assertGreaterEqual(control.height(), control.heightForWidth(control.width()), (width, name))
                parent = control.parentWidget()
                while parent is not None and parent is not root:
                    if isinstance(parent, widgets.SettingValuePill):
                        self.assertIsNone(parent.summary, (width, name, "native control behind summary"))
                    parent = parent.parentWidget()
                records.append(dict(width=width, control=name, geometry=control.geometry().getRect(), visible=True))
            for button in self.window.input_mode_choice._buttons.values():
                self.assertTrue(button.isVisibleTo(root), (width, button.text()))
                self.assertEqual(button.displayed_text(), button.text())
                self.assertTrue(button.parentWidget().rect().contains(button.geometry()), (width, button.text()))
                self.assertGreaterEqual(button.height(), button.heightForWidth(button.width()), (width, button.text()))
            self.assertEqual((Path(self.folder.name) / "settings.json").read_bytes(), saved)
        self.output("qt-initial-native-input-speed.json", records)

    def test_editor_caption_stays_with_its_editor(self):
        self.window._select_page("transfers")
        for disclosure in self.window._page_ledgers["transfers"].disclosures:
            disclosure.set_open(True)
        self.settle_disclosures()
        root = self.window.stack.currentWidget()
        editor = self.window.clipboard_privacy.exclusions
        caption = next(label for label in root.findChildren(QLabel)
                       if label.text() == "Clipboard exclusions" and label.isVisibleTo(root))
        self.assertIs(caption.parentWidget(), editor.parentWidget())

    def test_long_receive_destination_elides_on_one_line_with_full_accessible_text(self):
        self.window._select_page("transfers")
        self.settle()
        view = self.window.files_page
        path = "C:\\Users\\Synthetic account\\" + "Long destination folder\\" * 12 + "Incoming files"
        view.destination = path
        view.refresh_destination()
        for width in (640, 900, 1400):
            self.window.resize(width, 900)
            self.settle()
            note = view.destination_note
            caption = f"Save received files to {path}."
            self.assertEqual(note.toPlainText(), caption)
            self.assertEqual(note.accessibleDescription(), caption)
            self.assertEqual(note.toolTip(), caption)
            self.assertNotIn("\n", note.displayed_text())
            self.assertLessEqual(note.fontMetrics().horizontalAdvance(note.displayed_text()),
                                 note.contentsRect().width())
            self.assertLess(note.geometry().bottom(), view.choose_destination.y())

    def test_phone_headers_and_reading_groups_fit(self):
        for width in (640, 900, 1400):
            self.window.resize(width, 900)
            self.window._select_page("mobile")
            self.settle()
            for peer in self.window.stack.currentWidget().findChildren(machines_win.PeerRow):
                if not peer.isVisibleTo(self.window.stack.currentWidget()):
                    continue
                for control in (peer.rename_button, peer.remove_button, peer.in_use):
                    self.assertGreaterEqual(control.width(), control.minimumSizeHint().width(), (width, control.text()))
                    rect = control.geometry()
                    rect.moveTopLeft(control.mapTo(peer, QPoint(0, 0)))
                    self.assertTrue(peer.rect().contains(rect), (width, control.text(), rect))
            self.window._select_page("app")
            self.settle()
            for row in self.window.app_setting_rows.values():
                if row.help.isVisibleTo(row):
                    heading = QRect(row.heading.mapTo(row, QPoint()), row.heading.size())
                    help_box = QRect(row.help.mapTo(row, QPoint()), row.help.size())
                    self.assertTrue(row.rect().contains(heading), (width, row.heading.text()))
                    self.assertTrue(row.rect().contains(help_box), (width, row.heading.text()))
                    self.assertGreaterEqual(help_box.top(), heading.bottom() + 1, (width, row.heading.text()))
                    self.assertLessEqual(help_box.top() - heading.bottom() - 1, 8, (width, row.heading.text()))

    def test_all_native_setting_controls_use_balanced_rows(self):
        missing, summaries = [], []
        for page in pages_win.KEYS:
            if page in ("crossing", "design"):
                continue
            self.window._select_page(page)
            self.settle()
            root = self.window.stack.currentWidget()
            for control in root.findChildren(QWidget):
                if not isinstance(control, (widgets.Switch, QCheckBox, QComboBox, QSlider)) or not control.isVisibleTo(root):
                    continue
                if isinstance(control, machines_win._DirectionChoice):
                    # Input direction has its own settings row in the computer card.
                    peer = control.parentWidget()
                    while peer is not None and not isinstance(peer, machines_win.PeerRow):
                        peer = peer.parentWidget()
                    self.assertEqual(page, "computers")
                    self.assertIsNotNone(peer)
                    self.assertIs(control, peer.direction_choice)
                    self.assertTrue(peer._direction_row.isAncestorOf(control))
                    self.assertTrue(peer._toggles.isAncestorOf(peer._direction_row))
                    self.assertTrue(peer.rect().contains(
                        QRect(control.mapTo(peer, QPoint()), control.size())))
                    continue
                parent = control.parentWidget()
                while parent is not None and not parent.property("balanced_value_well") and not isinstance(parent, (
                        widgets.FormRow, app_settings.PropertyRow, widgets.SettingValuePill,
                        feature_ledger._InlineCapabilityRow)):
                    parent = parent.parentWidget()
                if parent is None:
                    missing.append((page, type(control).__name__, control.accessibleName()))
            for pill in root.findChildren(widgets.SettingValuePill):
                if pill.isVisibleTo(root) and pill.summary is not None:
                    summaries.append((page, pill.summary.text()))
                    if not pill.summary.text().strip():
                        missing.append((page, "blank rich summary", pill.control.accessibleName()))
        self.output("qt-native-setting-controls.json", dict(missing=missing, summaries=summaries))
        self.assertEqual(missing, [])

    def test_idle_scrollbars_have_no_visible_track(self):
        checked = []
        for page in pages_win.KEYS:
            self.window._select_page(page)
            self.settle()
            root = self.window.stack.currentWidget()
            scrolls = [root] if isinstance(root, QScrollArea) else root.findChildren(QScrollArea)
            for scroll in scrolls:
                bar = scroll.verticalScrollBar()
                if not bar.isVisible():
                    continue
                QTest.qWait(500)
                image = bar.grab().toImage()
                colours = {image.pixelColor(x, y).name() for x in range(image.width())
                           for y in range(image.height())}
                if page in ("audio", "computers", "overview") and bar.maximum() > 0:
                    self.assertGreater(len(colours), 1, (page, "overflow scrollbar should show its thumb", colours))
                else:
                    self.assertEqual(len(colours), 1, (page, colours))
                checked.append(page)
        self.output("qt-idle-scrollbars.json", checked)
        self.assertTrue(checked)

    def test_property_rows_attach_large_editors(self):
        from PySide6.QtWidgets import QVBoxLayout
        pane = QWidget()
        pane.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        pane.resize(600, 600)
        layout = QVBoxLayout(pane)
        choice = widgets.Choice([("a", "First"), ("b", "Second"), ("c", "Third"), ("d", "Fourth")], 2, "a")
        row = app_settings.PropertyRow("Example setting", choice.view)
        following = app_settings.PropertyRow("Following setting", widgets.Switch(""))
        layout.addWidget(row)
        layout.addWidget(following)
        layout.addStretch(1)
        pane.show()
        self.settle()
        self.assertIsNotNone(row.holder.details.parentWidget())
        self.assertTrue(row.holder.details.isVisibleTo(row))
        self.assertTrue(choice.view.isVisibleTo(row))
        self.assertIsInstance(row.holder.summary, QLabel)
        body = row.holder.details
        self.assertEqual(body.geometry().left(), row.header.geometry().left())
        self.assertEqual(body.geometry().right(), row.header.geometry().right())
        self.assertEqual(body.geometry().top(), row.header.geometry().bottom() + 1)
        # 332e8189a ("Keep inline settings compact") cut PropertyRow's title band to 30 px after this
        # check was written; a35d8d50b moved the passive pill check above to 30 for PropertyRow.
        self.assertGreaterEqual(row.header.height(), 30)
        self.assertTrue(body.rect().contains(choice.view.geometry()))
        self.assertGreaterEqual(choice.view.height(), choice.view.heightForWidth(choice.view.width()))
        self.assertGreaterEqual(following.y(), row.geometry().bottom() + 1)
        self.assertIs(row.holder.details.window(), pane)
        pane.close()


if __name__ == "__main__":
    import unittest
    unittest.main()
