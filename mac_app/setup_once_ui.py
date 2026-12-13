"""The Mac consent sheet for setup requested by a paired desktop."""

import AppKit

from core import setup_once
from core.i18n import tr


def consent_alert(name, feature):
    alert = AppKit.NSAlert.alloc().init()
    alert.setMessageText_(setup_once.prompt_text(name, feature))
    alert.setInformativeText_(setup_once.prompt_detail(feature))
    alert.addButtonWithTitle_(tr("Turn on")).setKeyEquivalent_("")
    alert.addButtonWithTitle_(tr("Not now")).setKeyEquivalent_("\r")
    return alert


def show(window, name, feature, answer):
    alert = consent_alert(name, feature)

    def finished(response):
        answer(response == AppKit.NSAlertFirstButtonReturn)

    if window.isVisible():
        if window.attachedSheet() is not None:
            return False
        alert.beginSheetModalForWindow_completionHandler_(window, finished)
    else:
        finished(alert.runModal())
    return True
