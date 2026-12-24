from . import secure_approval as approval
from .i18n import tr


def digits(view):
    return f"{view.digits[:3]} {view.digits[3:]}" if view.digits else ""


def _common(view, name):
    if view.state == approval.COMPARE:
        return tr("Compare the digits on both computers. Choose Numbers match on each only if all digits match. Do not enter these digits in a code field.")
    if view.state == approval.CONFIRMED:
        return tr("Waiting for confirmation on the other computer.")
    if view.state == approval.DONE:
        return tr("Secure input permission updated.")
    if view.reason == approval.UNAVAILABLE:
        return tr("{name} did not answer. Update Beamer on both computers, then approve again.").format(name=name)
    if view.reason == approval.STORE:
        return tr("The key store on this computer is locked or unavailable. Unlock it, then approve again.")
    return tr("Nothing was approved. Start again on both computers.")


def on_pc(view, name):
    if view.state == approval.WAITING:
        return tr("On {name}, open Beamer and choose Computers, More, then Secure input for this PC. Both computers need this version of Beamer.").format(name=name)
    return _common(view, name)


def on_driver(view, name):
    if view.state == approval.WAITING:
        return tr("On {name}, open Beamer and choose Readiness, then Approve secure input for this computer. Both computers need this version of Beamer.").format(name=name)
    return _common(view, name)
