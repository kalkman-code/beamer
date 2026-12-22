"""Prerelease marks for new and experimental surfaces.

Pure, so both apps and their tests share one list. Every id in SURFACES is drawn by exactly one badge per app. Every settings
key 1.6 added is in SETTINGS, mapped to the badge that covers the place it is set. A 1.6 setting
added later without an entry fails core/tests/test_alpha.py, and a surface listed here without a
badge on screen fails each app's alpha test.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from core.i18n import N_, tr

LABEL = N_("Alpha")
TIP = N_("New in Beamer 1.6 and still in alpha: it may change or misbehave.")


def _version() -> str:
    """The VERSION file each app reads: py2app's Resources, PyInstaller's bundle, else the source tree.
    __spec__.origin, not __file__, for the reason core/i18n.py's locales_dir gives."""
    for root in (os.environ.get("RESOURCEPATH"), getattr(sys, "_MEIPASS", None), Path(__spec__.origin).resolve().parent.parent):
        if root and (Path(root) / "VERSION").is_file():
            return (Path(root) / "VERSION").read_text(encoding="utf-8").strip()
    return ""


def shown_for(version: str) -> bool:
    return "-alpha." in str(version or "")


# Read once: a running app's version cannot change. Tests set it directly.
_BUILD_VERSION = _version()
ACTIVE = shown_for(_BUILD_VERSION)
BETA_ACTIVE = "-beta." in _BUILD_VERSION
BETA_SURFACES = frozenset({"page-mobile"})
BETA_LABEL = N_("Beta")
BETA_TIP = N_("Still in beta: this feature may change or misbehave.")
if BETA_ACTIVE:
    LABEL = BETA_LABEL
    TIP = BETA_TIP


# A feature that ships in a release while it is still being proven keeps the same mark in every
# build, reading Experimental. Audio graduated in 1.6.2.
EXPERIMENTAL = frozenset()
EXPERIMENTAL_LABEL = N_("Experimental")
EXPERIMENTAL_TIP = N_("Experimental: this feature may change or misbehave.")


def marked(surface: str | None) -> bool:
    return bool(surface) and (surface in EXPERIMENTAL or surface in BETA_SURFACES or ACTIVE)


def label(surface: str | None = None) -> str:
    """The untranslated word a surface's mark shows."""
    if surface in BETA_SURFACES:
        return BETA_LABEL
    return EXPERIMENTAL_LABEL if surface in EXPERIMENTAL else LABEL


def tip(surface: str | None = None) -> str:
    if surface in BETA_SURFACES:
        return BETA_TIP
    return EXPERIMENTAL_TIP if surface in EXPERIMENTAL else TIP


# Sidebar pages whose heading carries the mark for their 1.6 settings. New pages mark the full
# page; the existing App page carries the mark for its new tray response setting.
PAGES = ("mobile", "files", "app")


def page_surface(key: str) -> str:
    return f"page-{key}"


def page_mark(key: str, *, sidebar: bool = False) -> str | None:
    """The surface whose mark a page's sidebar row and heading carry, if it has one."""
    surface = page_surface(key)
    if sidebar and surface in BETA_SURFACES:
        return None
    return surface if key in PAGES or surface in EXPERIMENTAL else None


# The offered effects new in 1.6 are marked on their rows in both effect libraries. Retired effects
# are offered nowhere, so they carry no mark.
EFFECTS = {
    "two_portals": "fx-two-portals", "ko_burst": "fx-ko-burst", "bubble": "fx-bubble",
    "pipe_pop": "fx-pipe-pop", "swirl_gate": "fx-swirl-gate", "rocket_spark": "fx-rocket",
    "rocket": "fx-rocket", "rocket_blast": "fx-rocket", "ink-splat": "fx-ink-splat",
    "lightning_hop": "fx-lightning-hop", "slingshot": "fx-slingshot", "trapdoor": "fx-trapdoor",
    "charge_orb": "fx-charge-orb",
}

# The colour packs new in 1.6, marked in the text of their Colour menu entry.
PACKS = frozenset({
    "alloy", "bubble_print", "elastic", "ink_splat_sunday_print", "ion_drive", "ko_burst_felt_tip",
    "ko_burst_halftone", "ko_burst_sunday_print", "linked_portals", "pipe_pop_felt_tip",
    "pipe_pop_halftone", "pipe_pop_sunday_print", "prismatic", "smoke_ink", "solar_arc", "static",
    "storm", "swirl_gate_felt_tip", "swirl_gate_halftone", "swirl_gate_sunday_print",
    "trapdoor_felt_tip", "trapdoor_halftone", "trapdoor_sunday_print",
})

# Group feature marks by how they are drawn.
# A badge beside the surface's title in the settings window.
BADGED = (
    "page-mobile", "page-files", "page-app", "files-pinned-portal", "design-live-portals",
    "overview-groups", "overview-phone-context", "overview-support-report", "overview-use-on-this-pc",
    "overview-network-pairing",
    "crossing-own-screens", "crossing-local-actions", "crossing-mouse-shortcuts", "crossing-vm-display",
    "crossing-fullscreen-visits",
    "keyboard-input-mode", "keyboard-input-sources", "keyboard-key-routes", "keyboard-key-route-sources",
    "design-saved-designs", "design-effect-library", "design-custom-colour", "design-surprise",
    "connection-audio-follow",
    *sorted(set(EFFECTS.values())),
)
# Text the window does not own (a menu entry, a window or notification title, an OS menu): the
# title gains " (Alpha)" through `titled`.
TITLED = (
    "design-colour-packs", "window-zoom", "shell-beam-to-finder", "shell-beam-to-explorer",
    "overlay-phone-zone", "notify-file-offer", "language-options", "crossing-drawn-path", "design-chooser",
)
SURFACES = BADGED + TITLED

# Settings keys new in 1.6, each mapped to the mark that covers where it is set.
SETTINGS = {
    'portal_peek_enabled': 'design-live-portals', 'pinned_portal': 'files-pinned-portal',
    "files_receive": "page-files", "files_receive_peers": "page-files",
    "files_max_mib": "page-files", "files_destination": "page-files",
    "clipboard_send_enabled": "page-files", "clipboard_receive_enabled": "page-files",
    "clipboard_excluded_apps": "page-files",
    "clipboard_file_paste": "page-files", "clipboard_file_paste_max_mb": "page-files",
    "phone_zone": "page-mobile", "mobile_shortcuts": "page-mobile",
    "mobile_ever_paired": "page-mobile",
    "tray_response_time": "page-app",
    "ui_font": "page-app", "ui_text_size": "page-app", "local_control_enabled": "page-app", "sidebar_by_task": "page-app",
    "disable_awdl_while_linked": "overview-network-pairing",
    "audio_follow": "connection-audio-follow",
    "display_peers": "crossing-vm-display",
    "headless_viewer_enabled": "crossing-fullscreen-visits", "headless_session": "crossing-fullscreen-visits",
    "virtual_desktops": "crossing-local-actions",
    "application_shortcuts": "crossing-local-actions",
    "shake_animation": "crossing-local-actions",
    "crossing_excluded_apps": "crossing-local-actions",
    "cursor_centering": "crossing-local-actions",
    "centre_pointer_on_leave": "crossing-local-actions",
    "screen_landing": "crossing-local-actions",
    "crossing_resistance": "crossing-own-screens",
    "own_screens_resistance": "crossing-own-screens", "own_screens_resistance_px": "crossing-own-screens",
    "own_screens_hold_full_screen": "crossing-own-screens",
    "own_screens_drag_bypass": "crossing-own-screens",
    "local_displays": "crossing-own-screens",
    "input_mode": "keyboard-input-mode",
    "sync_keyboard_layout": "keyboard-input-mode", "keyboard_sync": "keyboard-input-mode",
    "independent_sources": "keyboard-input-sources", "keyboard_source": "keyboard-input-sources",
    "pointer_source": "keyboard-input-sources",
    "shared_pointer_mode": "keyboard-input-sources",
    "cursor_concealment": "cursor-concealment",
    "key_routes": "keyboard-key-routes", "key_route_sources": "keyboard-key-route-sources",
    "mouse_back_home": "crossing-mouse-shortcuts", "mouse_forward_cycle": "crossing-mouse-shortcuts",
    "home_pill": "crossing-mouse-shortcuts",
    "media_policy": "keyboard-key-routes", "media_route_mode": "keyboard-key-routes",
    "home_chord": "crossing-mouse-shortcuts",
    "pause_chord": "crossing-mouse-shortcuts", "escape_home": "crossing-mouse-shortcuts",
    "crossing_modifier": "modifier-crossing",
    "ui_zoom": "window-zoom",
    "desktop_context": "overview-phone-context",
    "crossing_designs": "design-effect-library",
    "style_favourites": "design-effect-library",
    "shortcut_colour": "design-colour-packs",
    "surprise_style": "design-surprise", "surprise_style_pool": "design-surprise",
    "surprise_styles": "design-surprise", "surprise_colour": "design-surprise",
    "surprise_size": "design-surprise", "surprise_length": "design-surprise",
    "beam_source": "beam-source", "beam_capture_enabled": "beam-source",
    "beam_trigger": "beam-source", "beam_show_feedback": "beam-source",
    "node_mode": "overview-groups", "node_children": "overview-groups",
    "node_parent_snapshot": "overview-groups", "node_proposals": "overview-groups",
    "node_revocations": "overview-groups", "node_child_revocations": "overview-groups",
    "node_revoked_permissions": "overview-groups",
}

# 1.6 changes judged not to be new surfaces, so deliberately unmarked (reasons in the inventory).
UNMARKED = {
    "pair-nearby-numbers": "Pair nearby existed in 1.5.10; 1.6 changed its wording and digit count.",
    "per-monitor-layout": "The monitor map existed in 1.5.10; 1.6 added snapping on the same map.",
    "identify-screens": "The Identify screens button existed in 1.5.10.",
    "beam-source": "Beam was already an optional 1.6 feature; moving it into Extras adds no new surface.",
    "modifier-crossing": "Research-only modifier crossing is disabled by its feature flag.",
    "cursor-concealment": "Local pointer concealment has no settings-window control (CURSORPREDICT brief).",
}


def titled(text: str) -> str:
    """`text` with the Alpha mark, for a title the window does not draw, in an alpha build."""
    return tr("{title} (Alpha)").format(title=text) if ACTIVE else text


def language_name(code: str, name: str) -> str:
    return titled(name) if code not in {"en", "it"} else name
