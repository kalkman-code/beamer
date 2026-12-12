"""Capability descriptions stay close to their headings when a row has spare height."""

import os
import sys
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.append(str(Path(__file__).resolve().parents[2]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QRect, Qt
from PySide6.QtGui import QColor, QFontMetrics, QImage, QPainter
from PySide6.QtWidgets import (QApplication, QComboBox, QLabel, QStyle, QStyleOptionViewItem,
                               QTreeWidget, QTreeWidgetItem, QWidget)

import feature_ledger
import theme
import widgets


class FeatureHeaderGeometryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        cls.app.setFont(theme.font(theme.TYPE["body"]))

    def test_selected_disclosure_paints_the_scope_and_chevrons_in_contrast_ink(self):
        colours = {"window": "#202020", "text": "#ffffff", "highlight": "#ffffff",
                   "highlight_text": "#000000", "disabled": "#808080"}
        previous_dark = theme.is_dark()
        self.addCleanup(theme.set_dark, previous_dark)
        with mock.patch.object(theme, "system_high_contrast", return_value=colours):
            theme.set_dark(True)

        tree = QTreeWidget()
        item = QTreeWidgetItem(tree)
        capability = feature_ledger.Capability(
            "synthetic", "", QWidget(tree), lambda: "Ready", "This computer", "", "app", lambda: "Ready")
        item.setData(0, Qt.ItemDataRole.UserRole, capability)
        item.setData(0, Qt.ItemDataRole.UserRole + 3, True)
        delegate = feature_ledger._DisclosureDelegate(tree)
        index = tree.indexFromItem(item)
        option = QStyleOptionViewItem()
        option.font = self.app.font()
        option.state = QStyle.StateFlag.State_Enabled | QStyle.StateFlag.State_Selected
        option.rect = QRect(0, 0, 760, 120)
        scale = 2
        black = QColor(colours["highlight_text"])
        white = QColor(colours["highlight"])

        def check_ink(image, box):
            crop = image.copy(box.x() * scale, box.y() * scale,
                              box.width() * scale, box.height() * scale)
            pixels = {crop.pixel(x, y) for y in range(crop.height()) for x in range(crop.width())}
            self.assertIn(white.rgb(), pixels, "selection background")
            self.assertIn(black.rgb(), pixels, "selected foreground")

        for roomy in (False, True):
            item.setData(0, Qt.ItemDataRole.UserRole + 2, roomy)
            for expanded in (False, True):
                item.setData(0, Qt.ItemDataRole.UserRole + 1, expanded)
                image = QImage(option.rect.size() * scale, QImage.Format.Format_RGB32)
                image.setDevicePixelRatio(scale)
                image.fill(QColor("#ff00ff"))
                painter = QPainter(image)
                try:
                    delegate.paint(painter, option, index)
                finally:
                    painter.end()

                # An empty title isolates the glyph just after the title's left edge.
                with self.subTest(roomy=roomy, expanded=expanded, part="chevron"):
                    check_ink(image, QRect(16, 3, 20, 34))
                if roomy:
                    reading = delegate.reading_rect(option.rect, capability)
                    scope = feature_ledger._short_scope(capability).upper()
                    metrics = QFontMetrics(theme.eyebrow_font())
                    with self.subTest(expanded=expanded, part="scope"):
                        check_ink(image, QRect(round(reading.right() + 8), option.rect.center().y() - 10,
                                               metrics.horizontalAdvance(scope), 20))

    def test_owned_headers_keep_nested_title_font_and_body_changes_live(self):
        controls = widgets.Module("Controls")
        choice = QComboBox()
        choice.addItems(["First choice", "Second choice"])
        controls.body.addWidget(choice)
        capability = feature_ledger.Capability(
            "synthetic", "Synthetic setting", controls, lambda: "Ready", "This computer",
            "A complete capability description.", "app", lambda: "Ready")
        page = feature_ledger.CapabilityLedgerPage(None, [("Settings", [capability])], always_open=True)
        page.setProperty("balanced_setting_rows", True)
        page.resize(700, 800)
        page.show()
        self.addCleanup(page.deleteLater)

        def settle():
            for _ in range(12):
                QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                self.app.processEvents()

        def change_title(header):
            title = next(label for label in header.words.findChildren(QLabel)
                         if label.text() == capability.title)
            title.setText("A complete longer capability title that wraps without losing words. " * 5)
            font = title.font()
            font.setPointSize(22)
            title.setFont(font)
            header.updateGeometry()

        def assert_header_fits(header):
            self.assertGreaterEqual(page.register.visualItemRect(item).height(), header.height())
            for label in header.words.findChildren(QLabel):
                if label.isVisibleTo(header) and label.wordWrap():
                    self.assertGreaterEqual(label.height() + 1, label.heightForWidth(label.width()))
                    self.assertTrue(header.rect().contains(QRect(label.mapTo(header, QPoint()), label.size())))

        settle()
        item = page._records[0][0]
        original = page._inline_controls[item][0]
        title = next(label for label in original.words.findChildren(QLabel)
                     if label.text() == capability.title)
        short_font = title.font()
        short_height = original.height()
        short_group = (title.height(), original.description.height(),
                       original.description.mapTo(original.words, QPoint()).y()
                       - title.mapTo(original.words, QPoint()).y() - title.height())
        with mock.patch.object(page, "_fit_register", wraps=page._fit_register) as fit:
            change_title(original)
            settle()
            self.assertGreater(fit.call_count, 0)
        assert_header_fits(original)
        for width in (640, 900, 640, 700):
            page.resize(width, page.height())
            settle()
            assert_header_fits(original)
        title.setText(capability.title)
        title.setFont(short_font)
        original.updateGeometry()
        settle()
        assert_header_fits(original)
        self.assertEqual(original.height(), short_height)
        self.assertEqual((title.height(), original.description.height(),
                          original.description.mapTo(original.words, QPoint()).y()
                          - title.mapTo(original.words, QPoint()).y() - title.height()), short_group)

        extra = widgets.ActionButton("Another native action")
        body_text = widgets.label("Initial body text", "note", wrap=True)
        controls.body.addWidget(extra)
        controls.body.addWidget(body_text)
        extra.show()
        body_text.show()
        page.refresh_states()
        settle()
        inserted = page._flat_headers[item]
        self.assertIsNot(inserted, original)
        with mock.patch.object(page, "_fit_register", wraps=page._fit_register) as fit:
            change_title(inserted)
            body_text.setText("Complete native body content that must remain readable. " * 30)
            font = body_text.font()
            font.setPointSize(18)
            body_text.setFont(font)
            inserted.updateGeometry()
            settle()
            self.assertGreater(fit.call_count, 0)
        assert_header_fits(inserted)
        self.assertGreaterEqual(body_text.height(), body_text.heightForWidth(body_text.width()))
        detail = page.register.itemWidget(item.data(0, Qt.ItemDataRole.UserRole + 3), 0)
        self.assertTrue(detail.rect().contains(QRect(body_text.mapTo(detail, QPoint()), body_text.size())))
        page.resize(900, page.height())
        settle()
        self.assertEqual(inserted.width(), page.register.viewport().width())
        extra.hide()
        page.refresh_states()
        settle()
        self.assertIs(page._inline_controls[item][0].control, choice)

    def test_flat_header_hint_is_its_height_for_the_row_width(self):
        cases = (
            ("pointer-speed", "Pointer speed and scrolling", "This PC"),
            ("beam", "Beam activation", "Shared desk"),
            ("beam-library", "Beam action library", "Shared desk"),
        )
        for key, title_text, _scope in cases:
            with self.subTest(key=key):
                controls = QWidget()
                controls.setProperty("module_scope", False)
                capability = SimpleNamespace(
                    key=key,
                    title=title_text,
                    description={
                        "pointer-speed": "Adjust pointer speed and scrolling.",
                        "beam": "Choose how Beam gestures start.",
                        "beam-library": "Choose actions for recognised gestures.",
                    }[key],
                    controls=controls,
                    state=lambda: "Ready",
                    state_text=lambda: "Ready",
                )
                header = feature_ledger._FlatCapabilityHeader(capability)
                self.addCleanup(header.deleteLater)
                self.addCleanup(controls.deleteLater)
                header.resize(760, 54)
                header.show()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                self.app.processEvents()
                # The register sizes the row from this hint; it must be the content's height at
                # the row's width, not a narrow wrapped guess.
                self.assertEqual(header.sizeHint().height(), header.heightForWidth(760))
                header.resize(760, header.sizeHint().height())
                QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                self.app.processEvents()
                margins = header.layout().contentsMargins()
                frame_height = header.height() - header.contentsRect().height()
                words_height = header.words.layout().totalHeightForWidth(header.words.width())
                self.assertLessEqual(header.sizeHint().height(),
                                     margins.top() + margins.bottom() + frame_height + words_height)
                for label in header.words.findChildren(QLabel):
                    self.assertTrue(label.isVisibleTo(header))
                    self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
                    self.assertTrue(header.rect().contains(
                        QRect(label.mapTo(header, QPoint()), label.size())))


class FlatHeaderRowTests(unittest.TestCase):
    """Real headers retain complete words and the balanced value well."""

    def test_open_card_header_rows_fit_their_words(self):
        import tempfile
        from PySide6.QtCore import Qt
        from phone_features_fixture import phone_features
        from test_settings_layout_acceptance import SyntheticWindow, write_synthetic_settings
        app = QApplication.instance() or QApplication([])
        with phone_features(), tempfile.TemporaryDirectory(prefix="beamer-headers-") as folder:
            window = SyntheticWindow(write_synthetic_settings(Path(folder)), input_controller_available=False)
            window.full_screen_timer.stop()
            window.refresh_timer.stop()
            window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            window.resize(1000, 800)
            window.show()
            try:
                checked = 0
                for ledger in window._capability_ledgers:
                    owners = [key for key, page in window._page_ledgers.items() if page is ledger]
                    self.assertEqual(len(owners), 1)
                    window._select_page(owners[0])
                    if hasattr(ledger, 'register'):
                        ledger._fit_register()
                    else:
                        ledger.refit()
                    for _ in range(4):
                        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
                        app.processEvents()
                    self.assertTrue(ledger.isVisibleTo(window), owners[0])
                    if not hasattr(ledger, 'register'):
                        from grouped_settings import OptionRow
                        design = owners[0] == 'design'
                        roots = (ledger.preview, ledger.sharing, ledger) if design else (ledger,)
                        grouped_rows = 0
                        for root in roots:
                            for row in root.findChildren(OptionRow):
                                if not row.isVisibleTo(root):
                                    continue
                                for label in (row.title, row.description):
                                    if not row.header.isAncestorOf(label) or not label.isVisibleTo(row.header):
                                        continue
                                    self.assertTrue(row.header.rect().contains(
                                        QRect(label.mapTo(row.header, QPoint()), label.size())))
                                    if label.wordWrap():
                                        self.assertGreaterEqual(label.height(),
                                                                label.heightForWidth(label.width()))
                                grouped_rows += 1
                        minimum = 3 if design else 1 if owners[0] == 'readiness' else 4
                        self.assertGreaterEqual(grouped_rows, minimum, owners[0])
                        checked += grouped_rows
                        continue
                    for item, header in ledger._flat_headers.items():
                        if item.isHidden() or header.picture is not None or header.width() < 300:
                            continue
                        key = item.data(0, Qt.ItemDataRole.UserRole).key
                        with self.subTest(key=key):
                            self.assertIs(ledger.register.itemWidget(item, 0), header)
                            self.assertTrue(header.isVisibleTo(window))
                            row = ledger.register.visualItemRect(item).height()
                            if widgets.balanced_setting_row(header):
                                self.assertGreaterEqual(row, feature_ledger.ROOMY_ROW_HEIGHT)
                                self.assertEqual(row, header.row_height(header.width()))
                                self.assertEqual(header.state_pill.size().toTuple(), (264, 48))
                                self.assertTrue(header.state_pill.isVisibleTo(header))
                                self.assertGreaterEqual(row, header.heightForWidth(header.width()))
                                for label in header.words.findChildren(QLabel):
                                    if label.isVisibleTo(header):
                                        self.assertTrue(header.rect().contains(
                                            QRect(label.mapTo(header, QPoint()), label.size())))
                                        if label.wordWrap():
                                            self.assertGreaterEqual(label.height(),
                                                                    label.heightForWidth(label.width()))
                            else:
                                self.assertLessEqual(row, max(54, header.heightForWidth(header.width())) + 2)
                            checked += 1
                self.assertGreaterEqual(checked, 3)
            finally:
                window.close()
                window.deleteLater()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
