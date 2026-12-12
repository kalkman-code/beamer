"""The Mac's consent prompt for a file offer received while receiving is off."""
import AppKit

from core.file_transfer import receive_prompt_text
from core.i18n import tr


def make_prompt(peer, name, size):
    title, question = receive_prompt_text(peer, name, size)
    alert = AppKit.NSAlert.alloc().init()
    alert.setMessageText_(title)
    alert.setInformativeText_(question)
    alert.addButtonWithTitle_(tr("Allow once")).setKeyEquivalent_("")
    alert.addButtonWithTitle_(tr("Always allow"))
    alert.addButtonWithTitle_(tr("Decline")).setKeyEquivalent_("\x1b")
    return alert
