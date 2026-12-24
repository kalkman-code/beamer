"""First-launch setup on the Mac: one needed step at a time, above Readiness.

Each button uses the page's existing control: the Accessibility and Input Monitoring requests,
the Computers pairing sheet, and System Settings for Local Network and Screen Recording, which
macOS grants only there. Steps come from core.first_setup; each one can be skipped.
"""

import logging

import AppKit
import Quartz

import mac_permissions
import macos_compat
import motion
import theme
import tokens
import widgets
from core import first_setup
from core.i18n import N_, tr

LOCAL_NETWORK_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_LocalNetwork"
SCREEN_RECORDING_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
SYSTEM_AUDIO_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_AudioCapture"
MICROPHONE_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"
PERMISSION_URLS = {
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "post_event": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "input_monitoring": "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent",
    "system_audio": SYSTEM_AUDIO_URL,
    "microphone": MICROPHONE_URL,
    "screen_recording": SCREEN_RECORDING_URL,
}
ACCESSIBILITY_PANE_TITLES = {
    "accessibility": N_("Accessibility"),
    "device_control": N_("Device Control and Data Access"),
    "protection_override": N_("System & App Protection Override"),
}


def accessibility_pane_name(version=None):
    return tr(ACCESSIBILITY_PANE_TITLES[macos_compat.accessibility_pane_variant(version)])


def permission_pane_name(key, version=None):
    if key in ("accessibility", "post_event"):
        return accessibility_pane_name(version)
    if key == "system_audio":
        return tr("System Audio Recording")
    if key == "microphone":
        return tr("Microphone")
    return tr(first_setup.TITLES[key])


def permission_step_title(key, version=None):
    if key == "accessibility":
        return accessibility_pane_name(version)
    return tr(first_setup.TITLES[key])


def post_event_description(version=None):
    return tr("Lets another computer click and type on this Mac, and lets local actions run. Managed in {pane}.").format(
        pane=accessibility_pane_name(version))


def screen_recording_granted():
    return bool(Quartz.CGPreflightScreenCaptureAccess())


def setup_flow(control):
    return first_setup.SetupFlow(
        "macos", first_setup.SetupRecord(first_setup.record_path(control.settings_store.path)))


def setup_needs(control):
    access, listening = control._setup_grants()
    post_event = control._grant("post_event")
    paired = control._paired()
    return {"accessibility": not access, "post_event": not post_event,
            "input_monitoring": not listening, "local_network": not paired,
            "screen_recording": not control._grant("screen_recording"), "pair": not paired}


def open_settings(url):
    opened = AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.URLWithString_(url))
    if not opened:
        logging.getLogger(__name__).warning("macOS did not open privacy settings")
    return bool(opened)


STALE_SYSTEM_AUDIO_DESCRIPTION = N_(
    "macOS is holding an old permission for Beamer. Remove Beamer from Screen & System Audio Recording with the minus button, then add it again."
)


def request_permission(record, key, request, *, denied=False, stale=False):
    # A declined request may never prompt again. The request's return value
    # cannot distinguish denial from a prompt that is still on screen.
    if key in record.asked or denied or stale:
        open_settings(PERMISSION_URLS[key])
    else:
        request()
        record.mark_asked(key)


def permission_title(record, key, *, denied=False, stale=False, version=None):
    if stale and key == "system_audio":
        return tr("Open Screen & System Audio Recording")
    if key in record.asked or denied:
        if key == "screen_recording":
            return tr("Open Screen Recording settings")
        return tr("Open {page} settings").format(page=permission_pane_name(key, version=version))
    if key == "accessibility":
        if macos_compat.accessibility_pane_variant(version) == "accessibility":
            return tr("Request Accessibility access…")
        return tr("Request {page} access…").format(page=accessibility_pane_name(version))
    if key == "post_event":
        return tr("Request control access…")
    if key == "input_monitoring":
        return tr("Request Input Monitoring access…")
    if key == "system_audio":
        return tr("Request System Audio Recording access…")
    if key == "microphone":
        return tr("Request Microphone access…")
    return tr("Request Screen Recording access…")


class SetupCard:
    def __init__(self, control, flow=None):
        self.control = control
        self.flow = flow if flow is not None else setup_flow(control)
        self.current = None
        self.relaunch_needed = False
        module = widgets.Module(spacing=10)
        self.view = module.view
        self.view.layer().setCornerRadius_(tokens.RADIUS["section"])
        module.add(widgets.eyebrow(tr(first_setup.TITLE)))
        self.count = widgets.Label("", theme.TYPE["small"], ink="ink_3")
        module.add(self.count.view)
        self.title = widgets.Label("", theme.TYPE["body"], 700)
        module.add(self.title.view)
        self.text = widgets.note("")
        module.add(self.text.view)
        self.grant = widgets.action_button(permission_title(self.flow.record, "accessibility"), self._grant, style="primary")
        self.local_network = widgets.action_button(
            tr("Open Local Network settings"), self._local_network, style="primary")
        self.pair = widgets.action_button(tr("Pair a computer"), self._pair, style="primary")
        self.actions = {"accessibility": self.grant, "post_event": self.grant, "input_monitoring": self.grant,
                        "screen_recording": self.grant, "local_network": self.local_network, "pair": self.pair}
        line = widgets.stack(vertical=False, spacing=8)
        for button in (self.grant, self.local_network, self.pair):
            line.addArrangedSubview_(button.view)
        line.addArrangedSubview_(widgets.hug(widgets.box(), AppKit.NSLayoutPriorityDefaultLow))
        module.add(line)
        self.cross = widgets.note(tr(first_setup.CROSS))
        module.add(self.cross.view)
        module.add(widgets.hairline())
        self.skip = widgets.action_button(tr(first_setup.SKIP), self._skip)
        self.skip_all = widgets.action_button(tr(first_setup.SKIP_ALL), self._skip_all, style="quiet")
        footer = widgets.stack(vertical=False, spacing=8)
        for button in (self.skip, self.skip_all):
            footer.addArrangedSubview_(button.view)
        footer.addArrangedSubview_(widgets.hug(widgets.box(), AppKit.NSLayoutPriorityDefaultLow))
        module.add(footer)
        self.skip_help = widgets.note("")
        module.add(self.skip_help.view)
        self.view.setAccessibilityLabel_(tr(first_setup.TITLE))

    def needs(self):
        return setup_needs(self.control)

    def is_open(self):
        return self.flow.view(self.needs()) is not None

    def refresh(self):
        view = self.current = self.flow.view(self.needs())
        motion.set_hidden(self.view, view is None)
        self._refresh_page_actions()
        if view is None:
            return
        self.count.set(tr(first_setup.STEP_COUNT).format(number=view.number, total=view.total))
        self.title.set(permission_step_title(view.key))
        description = tr(first_setup.TEXTS[view.key])
        if view.key in self.flow.record.asked:
            if view.key == "accessibility":
                description = tr("Lets Beamer move this Mac's pointer and type on it when another computer drives.")
            elif view.key == "post_event":
                description = post_event_description()
            elif view.key == "input_monitoring":
                description = tr("Lets Beamer read this keyboard and trackpad, to send them to another computer.")
        self.text.set(description)
        shown = self.actions[view.key]
        self.relaunch_needed = self._needs_relaunch(view.key)
        if self.relaunch_needed:
            self.text.set(tr("Relaunch Beamer to finish"))
            self.grant.set_title(tr("Relaunch"))
        elif shown is self.grant:
            self.grant.set_title(permission_title(self.flow.record, view.key))
        self.skip_help.set(tr(first_setup.SKIP_ALL_HELP if view.total == 1 else first_setup.SKIP_HELP))
        for button in (self.grant, self.local_network, self.pair):
            motion.set_hidden(button.view, button is not shown)
        motion.set_hidden(self.cross.view, view.key != "pair")
        # These are mutually exclusive labels; cross-fading briefly shows both actions.
        motion.set_hidden_now(self.skip.view, view.total == 1)
        motion.set_hidden_now(self.skip_all.view, view.total != 1)

    def _needs_relaunch(self, key):
        return (self.actions[key] is self.grant
                and self.control._permission_state(key) == mac_permissions.GRANTED_NEEDS_RELAUNCH)

    def run_again(self):
        self.flow.reopen()
        self.refresh()
        return self.current is not None

    def _grant(self):
        key = self.current.key if self.current is not None else None
        if key is not None and self._needs_relaunch(key):
            self.control.relaunch_(None)
            return
        if key in ("accessibility", "post_event", "input_monitoring"):
            self.control._setup_card_request(key)
        elif key == "screen_recording":
            request_permission(self.flow.record, key, Quartz.CGRequestScreenCaptureAccess)
        self.refresh()

    def _local_network(self):
        # macOS reports no Local Network state, so opening its settings completes the step;
        # pairing proves the access, and Run setup again shows the step while still unpaired.
        if open_settings(LOCAL_NETWORK_URL):
            self.flow.skip("local_network")
        self.refresh()

    def _pair(self):
        self.control._open_computer_pairing()

    def _skip(self):
        if self.current is not None:
            self.flow.skip(self.current.key)
        self.refresh()

    def _skip_all(self):
        self.flow.skip_all(self.needs())
        self.refresh()

    def _refresh_page_actions(self):
        if hasattr(self.control, "readiness_setup_again_row"):
            import readiness_page
            readiness_page.refresh_actions(self.control)
