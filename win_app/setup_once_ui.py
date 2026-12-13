"""Qt consent for setup requested by a paired desktop."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from core import setup_once
from core.i18n import tr


def consent_dialog(parent, name, feature):
    dialog = QMessageBox(parent)
    dialog.setWindowTitle(tr("Beamer"))
    dialog.setTextFormat(Qt.TextFormat.PlainText)
    dialog.setText(setup_once.prompt_text(name, feature))
    detail = setup_once.prompt_detail(feature)
    if detail:
        dialog.setInformativeText(detail)
    turn_on = dialog.addButton(tr("Turn on"), QMessageBox.ButtonRole.AcceptRole)
    later = dialog.addButton(tr("Not now"), QMessageBox.ButtonRole.RejectRole)
    dialog.setDefaultButton(later)
    dialog.setEscapeButton(later)
    return dialog, turn_on


def show(parent, name, feature, answer):
    dialog, turn_on = consent_dialog(parent, name, feature)

    def finished(_):
        answer(dialog.clickedButton() is turn_on)
        dialog.deleteLater()

    dialog.finished.connect(finished)
    dialog.open()
    return True
