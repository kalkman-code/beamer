"""Mounted adaptive modules retain their own width contract after page transfers."""

import unittest

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QBoxLayout, QVBoxLayout, QWidget

import test_qtport_pages as fixture
import theme
import widgets


class ModuleWidthForwarding(unittest.TestCase):
    def test_actual_module_width_reaches_its_callback_after_hidden_resize_and_return(self):
        app = QApplication.instance() or QApplication([])
        theme.init_fonts()
        app.setFont(theme.font(theme.TYPE["body"]))
        window = QWidget()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        layout = QVBoxLayout(window)
        module = widgets.Module('Synthetic adaptive module')
        layout.addWidget(module)
        calls = []
        module.adapt_to_width = calls.append
        self.addCleanup(window.deleteLater)
        self.addCleanup(window.close)
        for width in (900, 320, 900, 320):
            window.hide()
            window.resize(width, 200)
            window.show()
            fixture.settle(app)
            with self.subTest(width=width):
                self.assertTrue(calls, 'Mounted module did not forward its actual width')
                self.assertEqual(calls[-1], module.width())


class ExistingAdaptivePages(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    setUp = fixture.QtPortPages.setUp
    dispose = fixture.QtPortPages.dispose

    def test_files_and_mobile_keep_narrow_wide_and_return_geometry(self):
        for appearance in ('light', 'dark'):
            self.window._apply_appearance(appearance)
            for width in (1300, 640, 1300, 640):
                with self.subTest(appearance=appearance, width=width):
                    self.window._select_page('app')
                    self.window.resize(width, 720)
                    self.window._select_page('transfers')
                    fixture.settle(self.app)
                    files = self.window.files_page
                    buttons = (files.send_files, files.send_folder, files.paste)
                    # 2ce9bf73d fits the actual captions, spacing and insets.
                    body = files.send_module.body
                    room = files.send_module.contentsRect().width() - body.contentsMargins().left() - body.contentsMargins().right()
                    needed = sum(button.sizeHint().width() for button in buttons)
                    needed += (len(buttons) - 1) * files.send_actions.spacing()
                    expected = (QBoxLayout.Direction.TopToBottom if room < needed
                                else QBoxLayout.Direction.LeftToRight)
                    self.assertEqual(files.send_actions.direction(), expected)
                    for button in buttons:
                        self.assertTrue(button.isVisibleTo(files.send_module))
                        self.assertTrue(fixture.layout_fixture.SettingsLayoutAcceptance.paints_on_one_line(button))
                        rect = button.rect().translated(button.mapTo(files.send_module, QPoint()))
                        self.assertTrue(files.send_module.rect().contains(rect))
                    self.window._select_page('mobile')
                    fixture.settle(self.app)
                    mobile = self.window.mobile_page
                    for _label, control in mobile.zone_control_rows:
                        if control is mobile.phone_zone_screen:
                            # A native display name can need more than the compact control width.
                            self.assertGreaterEqual(control.maximumWidth(), 240)
                            self.assertLessEqual(control.maximumWidth(), max(240, mobile.phone_zone_module.width()))
                        else:
                            self.assertEqual(control.maximumWidth(), 240)
                        if control.isVisibleTo(mobile.phone_zone_module):
                            self.assertGreater(control.width(), 0)
                            rect = control.rect().translated(control.mapTo(mobile.phone_zone_module, QPoint()))
                            self.assertTrue(mobile.phone_zone_module.rect().contains(rect))
