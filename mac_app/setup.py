from __future__ import annotations

import os
import sys
from pathlib import Path

from setuptools import setup
from py2app.build_app import py2app


class AppKitBuild(py2app):
    def collect_recipedict(self):
        recipes = super().collect_recipedict()
        # The Tk recipe creates a GUI during packaging, even for an excluded node.
        # Beamer uses AppKit and has no Tk dependency.
        recipes.pop("tkinter", None)
        return recipes


sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.feature_flags import HEADLESS_ENABLED


VERSION = (Path(__file__).resolve().parent.parent / "VERSION").read_text().strip()
LOCALES_DIR = Path(__file__).resolve().parent.parent / "locales"


def bundle_localizations(locales_dir: Path = LOCALES_DIR) -> list[str]:
    """Derive Apple CFBundleLocalizations from shipped locales/*.po catalogues."""
    catalogue_names = {path.stem for path in locales_dir.glob("*.po")}
    catalogues = sorted({name.replace("_", "-") for name in catalogue_names} - {"en"})
    return ["en", *catalogues]
RELEASE_BUNDLE_ID = "uk.co.kalkman.beamer"
DEV_BUNDLE_ID = "uk.co.kalkman.beamer.dev"
RELEASE_BUNDLE_NAME = "Beamer"
DEV_BUNDLE_NAME = "Beamer Dev"


def is_dev_sign_identity(identity: str | None) -> bool:
    """Return True when *identity* selects ad-hoc or any non-Developer-ID signing."""
    value = (identity or "").strip()
    return bool(value) and not value.startswith("Developer ID Application: ")


def bundle_identity(
    sign_identity: str | None = None,
    *,
    dev_build: bool | None = None,
) -> tuple[str, str]:
    """Return (CFBundleIdentifier, display/bundle name) for the requested signing identity."""
    if dev_build is None:
        dev_build = os.environ.get("BEAMER_DEV_BUILD") == "1"
    if sign_identity is None:
        sign_identity = os.environ.get("BEAMER_SIGN_IDENTITY", "")
    if dev_build or is_dev_sign_identity(sign_identity):
        return DEV_BUNDLE_ID, DEV_BUNDLE_NAME
    return RELEASE_BUNDLE_ID, RELEASE_BUNDLE_NAME


BUNDLE_ID, BUNDLE_NAME = bundle_identity()


# Launch Services accepts only three integers in CFBundleShortVersionString, so a beta such as
# 1.5.0-beta.1 carries its release number there; the bundled VERSION file says beta to the user.
PLIST_VERSION = VERSION.split("-")[0]
BUILD = os.environ.get("BEAMER_BUILD", "1")
screen_view_library = os.environ.get('BEAMER_SCREEN_VIEW_MAC_LIBRARY')
screen_view_data = []
if screen_view_library:
    path = Path(screen_view_library)
    if not path.is_file() or path.name != 'libscreen-view-mac.dylib':
        raise ValueError('BEAMER_SCREEN_VIEW_MAC_LIBRARY must name the built source helper')
    screen_view_data.append(('screen-view-mac', [str(path)]))
MACOS_MINIMUM = "13.0" if HEADLESS_ENABLED else "10.15"
MACOS_MINIMUM_BY_ARCHITECTURE = (
    {"x86_64": MACOS_MINIMUM, "arm64": MACOS_MINIMUM}
    if HEADLESS_ENABLED else {"x86_64": "10.15", "arm64": "11.0"}
)


# py2app ignores setuptools' py_modules, and finds only what its import scan can see. The modules
# grouped_settings loads by name, and presentation_laser_overlay, were never scanned, so beta.30
# shipped without them and failed at startup with ImportError. They are named
# in `includes` as well, which py2app does honour.
MODULES = [
        "app_timer",
        "audio_page",
        "automatic_audio",
        "awdl_mac",
        "bridge",
        "clipboard_mac",
        "config",
        "crossing",
        "desktop_context_mac",
        "desktop_mac",
        "dock_visibility",
        "diagram",
        "edge_tools",
        "design_library",
        "design_page_model",
        "design_studio",
        "dropdown_choices",
        "inline_choice",
        "effects_overlay",
        "feature_details",
        "fn_language",
        "gestures",
        "grouped_settings",
        "hardware_mac",
        "headless_viewer",
        "phone_video_source",
        "phone_video_ui",
        "headless_session_state",
        "ignored_titles",
        "identify_overlay",
        "identify_screens_mac",
        "input_injector_mac",
        "key_codes",
        "keyboard_layout",
        "link_state",
        "local_displays",
        "login_item",
        "macos_compat",
        "update_install",
        "machines",
        "machines_panel",
        "media_keys",
        "motion",
        "notices",
        "notch_beam",
        "notch_island",
        "pages",
        "paint_diagnostics",
        "pointer_hide",
        "pointer_style_overlay",
        "portal_capture_mac",
        "portal_feature_mac",
        "pinned_portal_mac",
        "pinned_portal_settings",
        "presentation_laser_overlay",
        "previews",
        "no_unlock",
        "node_shell_mac",
        "qr",
        "readiness_page",
        "settings_store",
        "screen_view_capture",
        "screen_view_feature",
        "screen_view_source",
        "screen_view_window",
        "shell_send_mac",
        "instance_signal",
        "support_export",
        "support_page",
        "theme",
        "tokens",
        "tray_menu",
        "wake",
        "widgets",
        "windows_input",
        "window_zoom",
    ] + [path.stem for path in Path(__file__).resolve().parent.glob("grouped_*_pages.py")]


setup(
    name="Beamer",
    cmdclass={"py2app": AppKitBuild},
    version=PLIST_VERSION,
    app=["kvm_bridge_app.py"],
    py_modules=MODULES,
    # No Mac ships Hanken Grotesk or B612 Mono. macOS registers anything under
    # ATSApplicationFontsPath before the app runs, so the bundle carries the same files the
    # Windows receiver does rather than a second copy of them.
    data_files=[(
        "Fonts",
        [
            "../win_app/assets/HankenGrotesk-Variable.ttf",
            "../win_app/assets/B612Mono-Regular.ttf",
            "../win_app/assets/B612Mono-Bold.ttf",
        ],
    ), ("Licences", [
        "licences/B612Mono-OFL.txt",
        "licences/HankenGrotesk-OFL.txt",
        "licences/ChakraPetch-OFL.txt",
        "licences/LGPL-3.0.txt",
        "licences/PyInstaller-COPYING.txt",
    ]), ("", ["../VERSION", "../LICENSE", "../THIRD-PARTY-NOTICES.md"]),
        ("core", ["../core/design_preset.schema.json"]),
        ("locales", [str(path) for path in sorted(LOCALES_DIR.glob("*.po"))])]
        + screen_view_data,
    options={
        "py2app": {
            "argv_emulation": False,
            # Server ECDSA may be installed for tests, but desktop apps retain libsodium only.
            "excludes": ["tkinter", "_tkinter", "cryptography", "mac_app"],
            # PyNaCl (nacl) ships a compiled _sodium extension reached through cffi; naming both
            # packages keeps their data files and submodules in the bundle.
            "packages": ["rumps", "cffi", "nacl"],
            # core/effects.py imports its fx_* modules by name at first use, which py2app's import
            # scan cannot see, so they are named here or the bundle ships without a single effect.
            # Other explicit imports supplement the dependency scan; naming core whole would ship
            # its tests and Qt-only capture/portable modules too.
            "includes": [
                "objc", "AppKit", "ApplicationServices", "Quartz", "Foundation", "UserNotifications", "ScreenCaptureKit",
                "screen_view_source",
            ] + MODULES + sorted(f"core.{path.stem}" for path in (Path(__file__).resolve().parent.parent / "core").glob("*.py")
                       if path.stem != "__init__"),
            "iconfile": "../Beamer.icns",
            "plist": {
                "CFBundleDisplayName": BUNDLE_NAME,
                "CFBundleIdentifier": BUNDLE_ID,
                "CFBundleName": BUNDLE_NAME,
                "CFBundleShortVersionString": PLIST_VERSION,
                "CFBundleVersion": BUILD,
                "LSMinimumSystemVersion": MACOS_MINIMUM,
                "LSMinimumSystemVersionByArchitecture": MACOS_MINIMUM_BY_ARCHITECTURE,
                "LSUIElement": False,
                "NSHighResolutionCapable": True,
                "NSPrincipalClass": "NSApplication",
                "ATSApplicationFontsPath": "Fonts",
                "NSHumanReadableCopyright": "Copyright 2026 Toby Kalkman",
                "NSLocalNetworkUsageDescription": "Beamer needs to reach your other computers on your local network to share keyboard and mouse input.",
                "NSAppleEventsUsageDescription": "Beamer reads media details, presentation progress and speaker notes you choose to share with your paired devices.",
                "NSAudioCaptureUsageDescription": "Beamer captures this computer's playback only when you allow it, to send audio to your chosen paired computer.",
                "NSMicrophoneUsageDescription": "Beamer captures your microphone only when you turn on microphone sharing to send audio to your chosen paired computer.",
                "CFBundleLocalizations": bundle_localizations(),
                "CFBundleDevelopmentRegion": "en_GB",
            },
        }
    },
)
