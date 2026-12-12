import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.append(str(Path(__file__).resolve().parents[2]))

from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

import widgets
from core import i18n, locale


class VisibleTextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_authored_us_spelling_reaches_widgets_menus_tooltips_and_notices(self):
        notices = []

        def capture(_tray, title, body, *_args):
            notices.append((title, body))

        with mock.patch.object(locale, "is_us_region", return_value=True):
            with mock.patch.object(QSystemTrayIcon, "showMessage", capture):
                label = widgets.label(i18n.tr("Colourful behaviour"), "note")
                self.assertEqual(label.text(), "Colorful behavior")
                label.setText(i18n.tr("Favourite centre"))
                label.setToolTip(i18n.tr("Organising a colourful favourite"))
                menu = QMenu()
                action = menu.addAction(i18n.tr("Minimise"))
                self.assertEqual(action.text(), "Minimize")
                action.setText(i18n.tr("Initialising cancelled"))
                QSystemTrayIcon().showMessage(i18n.tr("Initialising"), i18n.tr("Cancelled colourful behaviour"))

        self.assertEqual(label.text(), "Favorite center")
        self.assertEqual(label.toolTip(), "Organizing a colorful favorite")
        self.assertEqual(action.text(), "Initializing canceled")
        self.assertEqual(notices, [("Initializing", "Canceled colorful behavior")])

    def test_sidebar_response_and_footer_translate_templates_before_peer_names(self):
        pseudo = i18n.load("qps")
        with mock.patch.object(i18n, "_translations", pseudo):
            sidebar = widgets.Sidebar([], lambda _key: None, foot="Beamer")
            try:
                self.assertEqual(sidebar.foot.toolTip(), i18n.tr("Open in your browser"))
                for peer in ("", "Favourite centre"):
                    for value in (17, None):
                        with self.subTest(peer=peer, value=value):
                            sidebar.set_link("good", "", peer, value, connected=True)
                            expected = (i18n.tr("Response: {value} ms").format(value=value)
                                        if value is not None else i18n.tr("Response: —"))
                            self.assertEqual(sidebar.response_time.text(), expected)
                            self.assertTrue(sidebar.response_time.toolTip().startswith("⟦"))
                            self.assertEqual(sidebar.response_time.accessibleName(),
                                             sidebar.response_time.toolTip())
                            if peer:
                                self.assertIn(peer, sidebar.response_time.toolTip())
                sidebar.set_link("quiet", "", connected=False)
                self.assertEqual(sidebar.response_time.accessibleName(),
                                 i18n.tr("Response time: disconnected"))
            finally:
                sidebar.deleteLater()
