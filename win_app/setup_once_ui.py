"""Modeless Qt consent and its countdown."""

from time import monotonic

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QLabel, QMessageBox

from core import setup_once
from core.i18n import CONSENT_SECONDS, approval_countdown, tr


def countdown(owner, update, decline, *, deadline=None):
    deadline = monotonic() + CONSENT_SECONDS if deadline is None else deadline
    timer = QTimer(owner)
    timer.setTimerType(Qt.TimerType.PreciseTimer)
    timer.setInterval(100)

    def tick():
        now = monotonic()
        if now >= deadline:
            timer.stop()
            decline()
        else:
            label = approval_countdown(deadline, now=now)
            if label != tick.label:
                tick.label = label
                update(label)

    now = monotonic()
    tick.label = approval_countdown(deadline, now=now)
    update(tick.label)
    if now >= deadline:
        timer.setInterval(0)
    timer.timeout.connect(tick)
    timer.start()
    return timer


def time_dialog(dialog, *, deadline=None):
    dialog.setWindowModality(Qt.WindowModality.NonModal)
    dialog.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    if isinstance(dialog, QMessageBox):
        detail = dialog.informativeText()
        update = lambda label: dialog.setInformativeText('\n\n'.join(filter(None, (detail, label))))
    else:
        label = QLabel(dialog)
        dialog.layout().addWidget(label)
        update = label.setText
    timer = countdown(dialog, update, dialog.reject, deadline=deadline)
    dialog.finished.connect(timer.stop)


def wait_for_decision(dialog):
    """Keep existing synchronous callers while leaving every window usable."""
    loop = QEventLoop(dialog)
    dialog.finished.connect(loop.quit)
    time_dialog(dialog)
    dialog.show()
    if dialog.isVisible():
        loop.exec()
    return dialog.result()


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
    time_dialog(dialog)
    dialog.show()
    return dialog.reject
