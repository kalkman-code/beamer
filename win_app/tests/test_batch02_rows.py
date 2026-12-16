"""Batch acceptance for attached settings rows, measured on each ledger page."""

import tempfile
import os
import unittest
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QScrollArea, QWidget

import motion
import theme
import widgets
from grouped_settings import ChildWell, DisclosureRow, OptionRow
from phone_features_fixture import phone_features
from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings
from shiboken6 import isValid


class Batch02RowGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features = phone_features()
        cls.features.__enter__()
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    @classmethod
    def tearDownClass(cls):
        cls.features.__exit__(None, None, None)

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="beamer-batch02-rows-")
        path = write_synthetic_settings(Path(self.folder.name))
        self.window = SyntheticWindow(path, input_controller_available=False)
        self.window.full_screen_timer.stop()
        self.window.refresh_timer.stop()
        self.window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.window.resize(900, 640)
        self.window.show()
        self.settle()

    def tearDown(self):
        watcher = self.window.settings_watcher
        self.window.close()
        self.window.deleteLater()
        QCoreApplication.sendPostedEvents(self.window, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.assertFalse(isValid(self.window))
        self.assertFalse(isValid(watcher))
        self.folder.cleanup()

    def settle(self):
        from PySide6.QtCore import QCoreApplication, QEvent
        for _ in range(8):
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
            self.app.processEvents()

    def finish_motion(self, root):
        self.settle()
        for _ in range(100):
            if not any(getattr(view, "_motion_runs", {}).get("shown") for view in root.findChildren(QWidget)):
                break
            QTest.qWait(10)
        self.settle()

    # Grouped settings replaced
    # every register's fold-out detail item with a row that owns its expansion: a DisclosureRow
    # that slides its ChildWell open, or a switch row whose ChildWell of child options sits under it.
    def expandable_rows(self, ledger):
        rows = []
        for row in ledger.findChildren(OptionRow):
            wells = row.findChildren(ChildWell, options=Qt.FindChildOption.FindDirectChildrenOnly)
            if wells and row.isVisibleTo(ledger) and row.header.isVisibleTo(ledger):
                if isinstance(row, DisclosureRow) and not row.has_content:
                    continue
                rows.append((row, wells[0]))
        return rows

    @staticmethod
    def scroll_of(ledger):
        parent = ledger.parentWidget()
        while parent is not None and not isinstance(parent, QScrollArea):
            parent = parent.parentWidget()
        return parent

    def open_row(self, ledger, row):
        if isinstance(row, DisclosureRow) and not row.is_open:
            self.scroll_of(ledger).ensureWidgetVisible(row.button, 0, 12)
            QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
            self.finish_motion(ledger)

    @staticmethod
    def following(row):
        """The next visible widget after the row in its parent layout."""
        layout = row.parentWidget().layout()
        index = layout.indexOf(row)
        for position in range(index + 1, layout.count()):
            widget = layout.itemAt(position).widget()
            if widget is not None and not widget.isHidden():
                return widget
        return None

    def test_expandable_rows_stay_attached_at_default_and_narrow_widths(self):
        failures = []
        covered = 0
        pages = []
        for width in (900, 480):
            self.window.resize(width, 640)
            self.settle()
            for page, ledger in self.window._page_ledgers.items():
                if not hasattr(ledger, "_records"):
                    continue
                self.window._select_page(page)
                self.settle()
                rows = self.expandable_rows(ledger)
                pages.append((page, len(ledger._records), len(rows)))
                for row, well in rows:
                    label = f"{page}/{row.title.text() or row.button.accessibleName()}@{width}"
                    self.open_row(ledger, row)
                    if not well.isVisibleTo(ledger):
                        if isinstance(row, DisclosureRow):
                            failures.append(f"{label}: the disclosure did not expose its options")
                        continue
                    covered += 1
                    header = row.header
                    if abs(well.x() - header.x()) > 1 or abs(well.width() - header.width()) > 1:
                        failures.append(f"{label}: well {well.geometry()} differs from header {header.geometry()}")
                    body = row.body
                    above = body.itemAt(body.indexOf(well) - 1).widget()
                    gap = well.y() - (above.y() + above.height())
                    if gap < 0 or gap > 6:
                        failures.append(f"{label}: well gap {gap}px")
                    if well.y() + well.height() > row.height():
                        failures.append(f"{label}: well overruns its row")
                    shown = [view for view in well.findChildren(QWidget)
                             if view.isVisibleTo(well) and view.width() > 0 and view.height() > 0]
                    if not shown:
                        failures.append(f"{label}: empty fold-out remains expandable")
                    below = self.following(row)
                    if below is not None and below.y() < row.y() + row.height():
                        failures.append(f"{label}: following row overlaps its options")
                    if isinstance(row, DisclosureRow) and below is not None:
                        open_y = below.y()
                        open_height = well.height()
                        QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
                        animation = getattr(well, "_motion_runs", {}).get("shown")
                        if animation is not None and animation.duration() > motion.DURATION:
                            failures.append(f"{label}: row animation lasts {animation.duration()}ms")
                        self.finish_motion(ledger)
                        closed_y = below.y()
                        if row.is_open or well.isVisibleTo(ledger):
                            failures.append(f"{label}: one click did not fold the options")
                        QTest.mouseClick(row.button, Qt.MouseButton.LeftButton)
                        self.finish_motion(ledger)
                        if abs((below.y() - closed_y) - open_height) > 2 or abs(below.y() - open_y) > 2:
                            failures.append(f"{label}: following row moved {below.y() - closed_y}px for "
                                            f"a {open_height}px well")
                    if isinstance(row, DisclosureRow):
                        for _ in range(20):
                            row.toggle()
                            row.toggle()
                        self.finish_motion(ledger)
                        if not row.is_open or not well.isVisibleTo(ledger) or well.height() <= 0:
                            failures.append(f"{label}: rapid toggles left the options folded")
                    toggle = row.control
                    if isinstance(toggle, widgets.Switch) and toggle.isEnabled():
                        before = toggle.isChecked()
                        QTest.mouseClick(toggle, Qt.MouseButton.LeftButton)
                        self.settle()
                        if toggle.isChecked() == before or not well.isVisibleTo(ledger):
                            failures.append(f"{label}: title switch did not act independently of the row")
                        QTest.mouseClick(toggle, Qt.MouseButton.LeftButton)
                        self.settle()
                    self.settle()
        self.assertGreater(covered, 0, f"no expandable rows: {pages}")
        self.assertEqual(failures, [], "\n".join(failures))

    def test_expanded_detail_rows_keep_panel_fill_across_pages_and_themes(self):
        failures = []
        checked = 0

        def matches(image, x, y, colour):
            actual = image.pixelColor(x, y)
            return max(abs(actual.red() - colour.red()), abs(actual.green() - colour.green()),
                       abs(actual.blue() - colour.blue())) <= 4

        for appearance in ("light", "dark"):
            self.window._apply_appearance(appearance)
            panel = QColor(theme.colour("panel"))
            for width in (900, 480):
                self.window.resize(width, 640)
                self.settle()
                for page, ledger in self.window._page_ledgers.items():
                    if not hasattr(ledger, "_records"):
                        continue
                    self.window._select_page(page)
                    self.settle()
                    for row, well in self.expandable_rows(ledger):
                        self.open_row(ledger, row)
                        if not well.isVisibleTo(ledger) or well.height() <= 4:
                            continue
                        self.scroll_of(ledger).ensureWidgetVisible(well, 0, 0)
                        self.settle()
                        # A card is panel; its well is the well colour, or panel when nested.
                        fill = panel if well.property("grouped") == "nested-well" else QColor(theme.colour("well"))
                        image = row.grab().toImage()
                        label = f"{page}/{row.title.text() or row.button.accessibleName()}@{width}/{appearance}"
                        checked += 1
                        if image.isNull() or well.geometry().bottom() >= image.height():
                            failures.append(f"{label}: row render is empty")
                            continue
                        above = row.body.itemAt(row.body.indexOf(well) - 1).widget()
                        for y in range(above.y() + above.height(), well.y()):
                            for x in range(well.x() + 2, well.x() + well.width() - 2, 4):
                                if not matches(image, x, y, panel):
                                    failures.append(f"{label}: ground colour in header/well band at ({x}, {y})")
                                    break
                            if failures and failures[-1].startswith(f"{label}:"):
                                break
                        if well.body.contentsMargins().left() == 0:
                            continue
                        left = well.x() + min(2, well.width() - 1)
                        # The first line is the well's top rule.
                        for y in range(well.y() + 2, well.y() + well.height() - 1, 4):
                            if not matches(image, left, y, fill):
                                actual = image.pixelColor(left, y).name()
                                failures.append(f"{label}: {actual} in well left padding at ({left}, {y}); "
                                                f"well={well.geometry()}")
                                break
        self.assertGreater(checked, 0, "no expanded detail rows sampled")
        self.assertEqual(failures, [], "\n".join(failures))

    def test_render_settings_pages_light_and_dark_at_wide_and_narrow_sizes(self):
        if not os.environ.get("BEAMER_BATCH02_RENDER"):
            self.skipTest("set BEAMER_BATCH02_RENDER to write renders")
        destination = Path(os.environ["BEAMER_BATCH02_RENDER"])
        destination.mkdir(parents=True, exist_ok=True)
        for appearance in ("light", "dark"):
            self.window._apply_appearance(appearance)
            for width in (900, 480):
                self.window.resize(width, 640)
                self.settle()
                for key in ("features", "transfers", "readiness", "advanced", "design", "audio", "mobile"):
                    self.window._select_page(key)
                    self.settle()
                    page = self.window.stack.currentWidget()
                    scroll = page if isinstance(page, QScrollArea) else page.findChild(QScrollArea)
                    document = scroll.widget() if scroll is not None else page
                    image = document.grab().toImage()
                    path = destination / f"{key}-{width}-{appearance}.png"
                    self.assertFalse(image.isNull(), f"empty render: {path}")
                    self.assertTrue(image.save(str(path)), f"could not save render: {path}")


if __name__ == "__main__":
    unittest.main()
