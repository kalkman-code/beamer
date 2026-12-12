"""Shared desktop row presentation; longer instructions stay with their controls."""

from core.i18n import N_

OPTION_PILL_SIZE = (160, 48)
STATE_PILL_SIZE = (264, 48)
SETTINGS_ROW_HEIGHT = 56
SETTINGS_CAPTION_MINIMUM = 120
SETTINGS_CONTROL_GAP = 16
SETTINGS_GROUPED_CONTROL_GAP = 12
SETTINGS_CHEVRON_GAP = 4
SETTINGS_CHEVRON_WIDTH = 16
SETTINGS_SIDEBAR_WIDTH = 208


def setting_header_width(caption, control, inset=0, gap=SETTINGS_CONTROL_GAP, minimum=SETTINGS_CAPTION_MINIMUM):
    return max(caption, minimum) + gap + control + inset

DESCRIPTIONS = {
    "crossing": N_("Move input between paired computers."),
    "crossing-overview": N_("Arrange screens to match your desk."),
    "crossing-profile": N_("Share or keep crossing profiles."),
    "crossing-ways": N_("Choose how input moves between screens."),
    "local-displays": N_("Add resistance between this computer's screens."),
    "own-screens": N_("Add resistance between this computer's screens."),
    "vm-display": N_("Assign screens to virtual machines."),
    "desktop-actions": N_("Switch desktops from screen zones."),
    "desktop-shortcuts": N_("Configure your desktop switching shortcuts."),
    "desktop-permissions": N_("Allow remote desktop switching requests."),
    "return-home": N_("Shake the pointer to return."),
    "mouse-shortcuts": N_("Assign shortcuts to mouse buttons."),
    "crossing-guard": N_("Keep local drags on screen."),
    "drag-protection": N_("Keep local drags on screen."),
    "edge-resistance": N_("Set resistance at screen edges."),
    "fullscreen-hold": N_("Prevent crossings from full-screen apps."),
    "shortcut": N_("Choose your input switching shortcut."),
    "keyboard-shortcut": N_("Choose your input switching shortcut."),
    "home-shortcut": N_("Set your emergency return shortcut."),
    "headless-screen": N_("Host a screen without hardware."),
    "linux-guidance": N_("Check your Linux desktop requirements."),
    "input-mode": N_("Choose keyboard, pointer or both."),
    "input-sources": N_("Separate keyboard and pointer sources."),
    "key-routes": N_("Send chosen keys between computers."),
    "key-source": N_("Choose which routed keys arrive."),
    "modifiers": N_("Match modifier keys across computers."),
    "local-keys": N_("Keep selected inputs on this computer."),
    "ignored-inputs": N_("Keep selected inputs on this computer."),
    "pointer-feel": N_("Adjust pointer speed and scrolling."),
    "pointer-speed": N_("Adjust pointer speed and scrolling."),
    "idle-pointer": N_("Hide the pointer when idle."),
    "media-keys": N_("Choose where media keys act."),
    "beam": N_("Choose how Beam gestures start."),
    "beam-library": N_("Choose actions for recognised gestures."),
    "beam-draft": N_("Create and edit gesture actions."),
    "styles": N_("Choose an animation by style."),
    "animation-styles": N_("Choose an animation by style."),
    "playback": N_("Adjust animation timing and placement."),
    "colours": N_("Choose preset or custom colours."),
    "colour-palette": N_("Choose preset or custom colours."),
    "effect-depth": N_("Adjust the animation's screen depth."),
    "effect-pace": N_("Adjust animation length and pace."),
    "shortcut-arrival": N_("Mark arrivals from switching shortcuts."),
    "live-portal": N_("Show paired screens in drop targets."),
    "shuffle": N_("Vary animation styles between crossings."),
    "on-screen": N_("Choose this screen's animation behaviour."),
    "on-screen-rate": N_("Choose this screen's animation behaviour."),
    "frame-rate": N_("Set the animation frame rate."),
    "animation": N_("Set the animation frame rate."),
    "saved-designs": N_("Save, import or apply designs."),
    "follow-design": N_("Match another paired computer's design."),
    "trackpad": N_("Choose feedback for trackpad crossings."),
    "phone-connection": N_("Pair phones and check available features."),
    "phone-zone": N_("Position your phone's file zone."),
    "sending": N_("Send files to paired computers."),
    "file-sending": N_("Send files to paired computers."),
    "receiving": N_("Choose how incoming files arrive."),
    "file-receiving": N_("Choose how incoming files arrive."),
    "file-activity": N_("Review recent file transfer activity."),
    "clipboard": N_("Control which clipboard data travels."),
    "pinned-portal": N_("Position a fixed file target."),
    "computers": N_("Pair and manage your computers."),
    "own-name": N_("Name this computer for pairing."),
    "access": N_("Check required permissions and access."),
    "link": N_("Check this computer's connection."),
    "groups": N_("Manage groups and sharing permissions."),
    "settings-sharing": N_("Choose which settings follow you."),
    "advanced-details": N_("Review connection and wake diagnostics."),
    "appearance": N_("Choose this window's visual appearance."),
    "startup": N_("Choose how Beamer starts up."),
    "tray": N_("Keep Beamer in the tray."),
    "updates": N_("Choose when Beamer checks updates."),
    "support": N_("Preview and save support reports."),
    "language": N_("Choose the language Beamer uses."),
    "diagnostics": N_("Check the connection and response times."),
    "connection": N_("Configure this computer's connection settings."),
}


def description_for(key, description):
    return DESCRIPTIONS.get(key, description)
