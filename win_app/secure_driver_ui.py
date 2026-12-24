from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QHBoxLayout, QPushButton, QVBoxLayout, QWidget

from core.i18n import tr
from core import secure_driver
import theme
import tokens
import widgets


class SecureDriverDialog(QDialog):
    def __init__(self, screen, parent=None):
        super().__init__(parent)
        self.model = screen
        self.shown = None
        self.buttons = {}
        self.setWindowTitle(tr("Secure input"))
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        column = QVBoxLayout(self)
        inset = round(tokens.GROUPED["option_inset"])
        column.setContentsMargins(inset, inset, inset, inset)
        column.setSpacing(12)
        self.title = widgets.label(screen.name, "grouped-option", wrap=True)
        self.text = widgets.label("", "note", wrap=True)
        self.text.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.digits = widgets.label("", "code")
        self.digits.setFont(theme.mono_font(theme.PAIRING_CODE))
        self.digits.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.actions = QWidget()
        self.actions.setProperty("vernier", "plain")
        self.line = QHBoxLayout(self.actions)
        self.line.setContentsMargins(0, 0, 0, 0)
        self.line.setSpacing(8)
        self.line.addStretch(1)
        for view in (self.title, self.text, self.digits, self.actions):
            column.addWidget(view)
        self.setMinimumWidth(420)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.refresh)
        self.finished.connect(lambda _result: self.model.close())
        self.refresh()
        self.timer.start()

    def refresh(self):
        shown = self.model.screen()
        if shown == self.shown:
            return
        self.shown = shown
        self.text.setText(shown.text)
        self.digits.setText(shown.digits)
        self.digits.setAccessibleName(tr("Pairing digits {digits}").format(digits=" ".join(shown.digits.replace(" ", ""))))
        self.digits.setVisible(bool(shown.digits))
        for button in self.buttons.values():
            self.line.removeWidget(button)
            button.hide()
            button.deleteLater()
        self.buttons = {}
        for action, title in shown.actions:
            button = self.buttons[action] = QPushButton(title)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _checked=False, action=action: self.act(action))
            self.line.addWidget(button)
        self.buttons[secure_driver.LEAVE].setDefault(True)
        self.buttons[secure_driver.LEAVE].setFocus()
        self.adjustSize()

    def act(self, action):
        self.model.act(action, self.shown)
        if self.model.closed:
            self.close()
        else:
            self.refresh()


def open_dialog(parent, identity, entry, name, **options):
    dialog = SecureDriverDialog(secure_driver.DriverApprovalScreen(identity, entry, name, **options), parent)
    dialog.show()
    return dialog
