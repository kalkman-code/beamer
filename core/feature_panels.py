"""Shared feature copy and cross-app settings-row names and defaults."""

import re

from core.i18n import N_


PANELS = {
    "crossing-overview": (N_("Arrange screens"), N_("Move"), N_("Place screens where they sit so input crosses in the right direction.")),
    "crossing-profile": (N_("Shared crossing profiles"), N_("Move"), N_("Keep your own crossing ways or use a shared desk profile.")),
    "crossing-ways": (N_("Crossing ways"), N_("Move"), N_("Choose the edges, corners and shortcuts that move input between computers.")),
    "own-screens": (N_("Resistance between screens"), N_("Move"), N_("Add resistance between this computer's screens to avoid accidental crossings.")),
    "vm-display": (N_("VM screen"), N_("Move"), N_("Use a host screen for a paired virtual machine and cross into it.")),
    "desktop-actions": (N_("Desktop actions"), N_("Move"), N_("Switch desktops or wrap the pointer when it reaches a chosen zone.")),
    "desktop-shortcuts": (N_("Keyboard shortcuts"), N_("Move"), N_("View, record, disable or reset Beamer’s shortcuts and desktop system shortcuts.")),
    "desktop-permissions": (N_("Desktop action permissions"), N_("Move"), N_("Allow remote desktop actions and choose which apps they leave alone.")),
    "return-home": (N_("Shake to come home"), N_("Move"), N_("Shake your mouse or trackpad to bring input back to this computer.")),
    "mouse-shortcuts": (N_("Mouse button shortcuts"), N_("Move"), N_("Use mouse buttons to return home or step through connected computers.")),
    "drag-protection": (N_("Protect local drags"), N_("Move"), N_("Keep a drag on this computer when its own pointer reaches an edge.")),
    "edge-resistance": (N_("Edge resistance"), N_("Move"), N_("Choose how far to push at an edge before input crosses.")),
    "fullscreen-hold": (N_("Full-screen protection"), N_("Move"), N_("Hold pointer crossings while an app on this screen is full screen.")),
    "keyboard-shortcut": (N_("Switch with a shortcut"), N_("Move"), N_("Record a switching key and choose how it selects another computer.")),
    "home-shortcut": (N_("Emergency return shortcut"), N_("Move"), N_("Record a shortcut that always brings keyboard, media keys and pointer home.")),
    "input-mode": (N_("Input to send"), N_("Control"), N_("Send keyboard and mouse together or keep one device here.")),
    "input-sources": (N_("Input sources"), N_("Control"), N_("Choose separate computers to supply keyboard and pointer input here.")),
    "key-routes": (N_("Send chosen keys elsewhere"), N_("Control"), N_("Send selected keys to another computer while your pointer stays here.")),
    "key-source": (N_("Allow routed keys"), N_("Control"), N_("Choose which computers may send routed keys to this computer.")),
    "modifiers": (N_("Modifier keys"), N_("Control"), N_("Choose how modifier keys behave when controlling another computer.")),
    "ignored-inputs": (N_("Keep keys and buttons here"), N_("Control"), N_("Reserve selected keys and mouse buttons for this computer while sharing input.")),
    "pointer-speed": (N_("Pointer speed and scrolling"), N_("Control"), N_("Adjust pointer and scroll speed when another computer drives this screen.")),
    "idle-pointer": (N_("Hide the idle pointer"), N_("Control"), N_("Hide this computer's pointer after remote control ends until a local device moves.")),
    "media-keys": (N_("Media keys"), N_("Control"), N_("Keep media keys here, follow the pointer, or choose one-way sharing.")),
    "beam": (N_("Beam activation"), N_("Extras"), N_("Choose the button or key used to draw a Beam gesture.")),
    "beam-library": (N_("Beam action library"), N_("Extras"), N_("Choose a set to review its saved actions and drafts.")),
    "beam-draft": (N_("Beam action drafts"), N_("Extras"), N_("Create and review an action draft. Drafts cannot run.")),
}

SETTING_ROWS = {
    "colour-palette": {"title": N_("Colours")},
    "file-sending": {"title": N_("Sending")},
    "file-receiving": {"title": N_("Receiving")},
    "media-keys": {"title": PANELS["media-keys"][0], "default": "local"},
}


def available_panels(panels, *, beam_actions_available, unavailable_keys=()):
    unavailable = set(unavailable_keys)
    return tuple(panel for panel in panels
                 if panel[0] not in unavailable
                 and (beam_actions_available or not panel[0].startswith("beam-")))


def is_repeated_row_label(label, title, description=""):
    def normalise(value):
        words = re.sub(r"[^\w]+", " ", str(value).casefold()).split()
        if words and words[-1] == "here":
            words.pop()
        return " ".join(words)

    value = normalise(label)
    return bool(value) and value in {normalise(title), normalise(description)}
